"""The list of variables libpq reads, and the Students refusal built on it."""
import os
import unittest
from unittest.mock import patch

from services.libpq_env import LIBPQ_VARIABLES, set_variables
from services.startup import StartupError
from services.students.__main__ import refuse_pg_environment

VALUE = 'synthetic-variable-value'
# libpq reads these too, but does not report them as defaults of a connection parameter.
NOT_REPORTED = {'PGSERVICEFILE', 'PGSYSCONFDIR', 'PGLOCALEDIR', 'PGDATESTYLE', 'PGTZ', 'PGGEQO', 'PGREQUIRESSL',
                'PGOAUTHDEBUG'}
# The postgres image and server tools set these. libpq never reads them.
NOT_LIBPQ = {'PGDATA': VALUE, 'PG_MAJOR': '18', 'PG_VERSION': '18.0', 'PGHOST_NOTE': VALUE, 'pghost': VALUE}


class LibpqEnvironmentTests(unittest.TestCase):
    def test_every_variable_is_refused_by_name_without_its_value(self):
        for name in sorted(LIBPQ_VARIABLES | NOT_REPORTED):
            for value in (VALUE, ''):
                with self.subTest(name=name, value=value), patch.dict(os.environ, {name: value}, clear=True):
                    self.assertEqual(set_variables(os.environ), [name])
                    with self.assertRaises(StartupError) as error:
                        refuse_pg_environment()
                    self.assertTrue(str(error.exception).startswith(name + ' must not be set'))
                    self.assertNotIn(VALUE, str(error.exception))

    def test_names_are_sorted_and_other_variables_are_ignored(self):
        self.assertEqual(set_variables({'PGUSER': VALUE, **NOT_LIBPQ, 'PGHOST': VALUE}), ['PGHOST', 'PGUSER'])
        with patch.dict(os.environ, NOT_LIBPQ, clear=True):
            self.assertEqual(set_variables(os.environ), [])
            refuse_pg_environment()

    def test_the_installed_libpq_reports_no_variable_outside_the_list(self):
        try:
            from psycopg.pq import Conninfo
        except ImportError:
            self.skipTest('needs psycopg and libpq (services/students/requirements.lock)')
        reported = {option.envvar.decode() for option in Conninfo.get_defaults() if option.envvar}
        self.assertIn('PGHOST', reported)
        self.assertEqual(reported - LIBPQ_VARIABLES, set())


if __name__ == '__main__':
    unittest.main()
