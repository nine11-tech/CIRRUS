"""Shared Auth /me and Students HTTP integration on synthetic private PostgreSQL."""
from contextlib import closing
from dataclasses import replace
from http.client import HTTPConnection
import json
import threading

from services.auth.http import auth_server
from services.auth.policy import Identity, Scope
from tests import test_postgresql_students as fixtures

PROJECT = fixtures.PROJECT
READ = fixtures.READ
ROSTER = fixtures.ROSTER
MANAGE = fixtures.MANAGE


class SharedValidator(fixtures.Validator):
    def __init__(self, modules):
        super().__init__(modules)
        self.identities = {
            handle: Identity(
                subject_id=principal.subject_id, project_id=principal.project_id,
                roles=principal.roles, human=principal.human,
                self_permissions=frozenset({'auth.self.read'}),
                project_permissions=principal.project_permissions,
                module_permissions={
                    module: frozenset(action for target, action in principal.module_grants if target == module)
                    for module in {target for target, _ in principal.module_grants}
                },
            ) for handle, principal in self.identities.items()
        }
        a, b = modules
        teacher = self.identities['teacher']
        self.identities.update({
            'mixed': replace(teacher, module_permissions={
                a: frozenset({READ, ROSTER, 'recognition.process'}),
                b: frozenset({'attendance.read'}),
            }, project_permissions=frozenset({'attendance.export'})),
            'unrelated': replace(teacher, module_permissions={
                a: frozenset({'attendance.read', 'recognition.process'}),
            }),
            'empty': replace(teacher, module_permissions={}),
            'wrong-module': replace(teacher, module_permissions={b: frozenset({READ, ROSTER})}),
            'worker': replace(teacher, subject_id='synthetic-worker', human=False, roles=frozenset({'worker'})),
            'human-worker': replace(teacher, roles=frozenset({'worker'})),
            'bad-grant': replace(teacher, module_permissions={a: frozenset({'invalid.permission'})}),
            'bad-module': replace(teacher, module_permissions={'invalid module': frozenset({'attendance.read'})}),
            'bad-output': {'subject_id': 'synthetic-forged', 'roles': ['admin']},
        })
        self.identities['service-admin'] = replace(
            self.identities['service-admin'], subject_id='synthetic-service-admin',
        )


class SharedAuthStudentsTests(fixtures.StudentsHTTPFixture):
    validator_type = SharedValidator

    def setUp(self):
        super().setUp()
        self.auth = auth_server(
            ('127.0.0.1', 0), self.validator,
            lambda module: Scope(PROJECT, module) if module in self.modules else None,
        )
        thread = threading.Thread(target=self.auth.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        thread.start()
        self.addCleanup(self.auth.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.auth.shutdown)

    def auth_me(self, actor):
        with closing(HTTPConnection('127.0.0.1', self.auth.server_port, timeout=5)) as connection:
            connection.request('GET', '/api/v1/auth/me', headers={
                'Authorization': 'Bearer ' + actor, 'X-Correlation-ID': fixtures.TRACE,
            })
            response = connection.getresponse()
            self.assertEqual(response.getheader('X-Correlation-ID'), fixtures.TRACE)
            return response.status, json.loads(response.read())

    def test_shared_scope(self):
        self.prepare()
        status, snapshot = self.request('POST', self.import_path, body=self.roster())
        self.assertEqual(status, 201)
        status, me = self.auth_me('mixed')
        self.assertEqual(status, 200)
        self.assertEqual(me, {
            'subject_id': 'synthetic-teacher', 'project_id': PROJECT, 'roles': ['teacher'],
            'module_ids': sorted(self.modules),
        })
        status, listing = self.request('GET', '/modules', actor='mixed')
        self.assertEqual((status, listing), (200, {'items': [
            {'module_id': self.modules[0], 'module_name': 'Synthetic Module'},
        ]}))
        self.assertLessEqual({item['module_id'] for item in listing['items']}, set(me['module_ids']))
        self.assertEqual(self.request('GET', self.import_path + '/current', actor='mixed'),
                         (200, dict(snapshot, official=True, current=True)))
        self.assertEqual(self.request('GET', '/rosters/' + snapshot['snapshot_id'], actor='teacher'),
                         (200, snapshot))
        before = self.database_calls
        self.error(self.request('GET', f'/modules/{self.modules[1]}/rosters/current', actor='mixed'),
                   403, 'forbidden')
        self.assertEqual(self.database_calls, before)

    def test_grants_and_projects(self):
        self.prepare()
        before = self.database_calls
        for actor in ('unrelated', 'empty', 'wrong-module', 'other-project'):
            self.error(self.request('GET', self.import_path + '/current', actor=actor), 403, 'forbidden')
        self.assertEqual(self.database_calls, before)
        for actor in ('unrelated', 'empty'):
            self.assertEqual(self.request('GET', '/modules', actor=actor), (200, {'items': []}))
        self.error(self.request('GET', '/modules', actor='other-project'), 403, 'forbidden')

    def test_credentials_and_bad_output(self):
        self.prepare()
        before = self.database_calls
        for actor, status, code in (
            (None, 401, 'unauthenticated'), ('invalid-token', 401, 'unauthenticated'),
            ('revoked', 401, 'unauthenticated'), ('invalid', 503, 'dependency_unavailable'),
            ('bad-grant', 503, 'dependency_unavailable'), ('bad-module', 503, 'dependency_unavailable'),
            ('bad-output', 503, 'dependency_unavailable'), ('validator-failure', 503, 'dependency_unavailable'),
        ):
            with self.subTest(actor=actor):
                self.error(self.request('POST', self.import_path, actor=actor, body=self.roster(),
                                        extra={'X-Role': 'admin', 'X-User-ID': 'synthetic-admin'}),
                           status, code)
        self.assertEqual(self.database_calls, before)
        self.assertEqual(self.request('GET', self.module_path, actor='teacher')[0], 200)
        self.validator.identities.pop('teacher')
        before = self.database_calls
        self.error(self.request('GET', self.module_path, actor='teacher'), 401, 'unauthenticated')
        self.assertEqual(self.database_calls, before)
        self.error(self.auth_me('teacher'), 401, 'unauthenticated')

    def test_denied_writes_never_connect(self):
        self.prepare()
        before = self.database_calls
        for actor in ('teacher', 'student', 'other-project', 'empty'):
            self.error(self.request('PUT', self.module_path + '/enrollments/' + self.students[0]['student_id'],
                                    actor=actor, body={'state': 'withdrawn'}),
                       403, 'forbidden')
            self.error(self.request('POST', self.import_path, actor=actor, body=self.roster()),
                       403, 'forbidden')
        self.assertEqual(self.database_calls, before)

    def test_nonhuman_policy(self):
        self.prepare()
        before = self.database_calls
        for path, body in (
            ('/students', {'student_id': 'SYN-SERVICE', 'student_name': 'Synthetic service fixture'}),
            ('/modules', {'module_id': 'synthetic-service-module', 'module_name': 'Synthetic service fixture'}),
        ):
            self.error(self.request('POST', path, actor='service-admin', body=body), 403, 'forbidden')
        self.assertEqual(self.database_calls, before)
        # Existing contracts deliberately omit human_only on module-scoped admin mutations.
        trace = 'synthetic-service-withdrawal'
        self.assertEqual(self.request(
            'PUT', self.module_path + '/enrollments/' + self.students[0]['student_id'],
            actor='service-admin', body={'state': 'withdrawn'}, trace=trace,
        ), (200, {'state': 'withdrawn'}))
        status, snapshot = self.request('POST', self.import_path, actor='service-admin',
                                        body=self.roster(students=self.students[1:]))
        self.assertEqual(status, 201)
        with self.connect() as db:
            audit = db.execute(
                'SELECT actor_id, correlation_id, module_id, before_state, after_state '
                'FROM students.sensitive_audit WHERE correlation_id = %s', (trace,),
            ).fetchone()
        self.assertEqual(audit, {
            'actor_id': 'synthetic-service-admin', 'correlation_id': trace, 'module_id': self.modules[0],
            'before_state': 'enrolled', 'after_state': 'withdrawn',
        })
        self.assertEqual(self.request('GET', self.import_path + '/current', actor='worker'),
                         (200, dict(snapshot, official=True, current=True)))
        self.error(self.request('GET', '/modules', actor='worker'), 403, 'forbidden')
        self.error(self.request('GET', self.import_path + '/current', actor='human-worker'), 403, 'forbidden')

    def test_shared_actor_and_replay(self):
        self.prepare()
        trace = 'synthetic-shared-actor'
        path = self.module_path + '/enrollments/' + self.students[0]['student_id']
        self.assertEqual(self.request('PUT', path, body={'state': 'withdrawn'}, trace=trace),
                         (200, {'state': 'withdrawn'}))
        # A replay uses the stored result even after another operation re-enrolls the student.
        self.assertEqual(self.request('PUT', path, body={'state': 'enrolled'}, key='synthetic-reenroll')[0], 200)
        self.assertEqual(self.request('PUT', path, body={'state': 'withdrawn'}, trace='synthetic-retry'),
                         (200, {'state': 'withdrawn'}))
        with self.connect() as db:
            rows = db.execute(
                'SELECT actor_id, correlation_id, module_id, before_state, after_state '
                'FROM students.sensitive_audit WHERE module_id = %s ORDER BY audit_id', (self.modules[0],),
            ).fetchall()
        self.assertEqual(rows, [
            {'actor_id': 'synthetic-admin', 'correlation_id': trace, 'module_id': self.modules[0],
             'before_state': 'enrolled', 'after_state': 'withdrawn'},
            {'actor_id': 'synthetic-admin', 'correlation_id': fixtures.TRACE, 'module_id': self.modules[0],
             'before_state': 'withdrawn', 'after_state': 'enrolled'},
        ])

    def test_official_names_and_hidden_snapshot(self):
        self.prepare()
        imported = [dict(student, student_name='  Synthetic Official Name  ') for student in self.students]
        status, snapshot = self.request('POST', self.import_path, body=self.roster(students=imported))
        self.assertEqual(status, 201)
        self.assertEqual(snapshot['students'], imported)
        self.assertEqual(self.request('GET', '/students/' + self.students[0]['student_id'], actor='teacher'),
                         (200, self.students[0]))
        # A caller with another module's roster permission cannot distinguish this ID from an absent ID.
        visible = self.request('GET', '/rosters/' + snapshot['snapshot_id'], actor='wrong-module')
        missing = self.request('GET', '/rosters/synthetic-missing', actor='wrong-module')
        self.error(visible, 404, 'not_found')
        self.assertEqual(visible, missing)
