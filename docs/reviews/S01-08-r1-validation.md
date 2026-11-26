# PR #86 — Corrections R1 et fusion préparée de dev

1. **Révision intégrée et état Git.** Branche
   `feat/S01-08-api-kafka-contracts`, initialement propre, HEAD conservé à
   `8158da82f2103d9f86f757d535de8b94a89f486a`. Deux fetchs ont confirmé
   `origin/dev = 2f65efc498c8ad94cec05f1154488b52e57779d2` (PR #85).
   Fusion exécutée : `git merge --no-commit --no-ff origin/dev`.
   `MERGE_HEAD` correspond à cette révision. Aucun commit, push, rebase, nouvelle
   PR ou fusion distante. L'index prépare le futur commit manuel de R3.

2. **Conflits.** `services/attendance/README.md` conserve les règles S01-02
   de dev et les liens de contrats S01-08 ; `services/recognition/README.md`
   conserve les expériences S01-03/S01-04 de dev et les contrats S01-08.
   `tests/test_foundation.py` conserve tous les tests de dev et les exclusions
   équivalentes `.git`, `.env`, `__pycache__`, `.local`, `.venv`.
   Ce dernier fichier est identique à dev. Les trois conflits ont été examinés
   des deux côtés, résolus et ajoutés à l'index.

3. **Fichiers.** L'inventaire exhaustif ci-dessous compare le résultat préparé
   au HEAD initial de S01-08. Les fichiers hérités de dev sont explicitement
   distingués des corrections de contrats. Aucune règle S01-02, migration
   S01-09, roadmap, dépendance, attribution de rôle ou fiche backlog n'est modifiée.

4. **Découverte officielle.** Students GET
   `/modules/{module_id}/rosters/current`, permission `students.roster.read`,
   renvoie snapshot/version, provenance, date, lignes ordonnées et assertions
   serveur `official/current`. Refus 401/403 ; 404 sans snapshot officiel valide ;
   503 sans autorité disponible. Attendance POST `/sessions` vérifie la sélection
   par REST autorisé ; 409 si elle est dépassée ou incohérente. Les séances
   existantes gardent leur snapshot immuable.

5. **Photo et reconnaissance.** Upload associé à la séance par son chemin ;
   201 expose photo/séance/corrélation sans promettre un job synchrone. GET des
   photos puis Recognition GET `/jobs?session_id=…&photo_id=…` permettent la
   récupération après rafraîchissement. `items: []` signifie visibilité différée.
   GET `/jobs/{job_id}` expose état et résultat nullable jusqu'à l'état terminal ;
   GET `/results/{result_id}` expose aussi les résultats failed/incomplete sans
   permettre leur finalisation. Déduplication, idempotence, reprises de transport
   et erreurs sont documentées. Kafka conserve les références Swift privées et
   ses schémas/topics/clés existants.

6. **Reprise de revue et export.** GET `/sessions/{session_id}/review` expose
   `review_id`, état, travail sauvegardé et révisions sauvegardée/courante.
   PUT `/review-draft` sauvegarde des décisions partielles motivées sans état
   finalisable. 404 sans revue ; 401/403 selon l'accès au module de la ressource.
   Chaque CSV exige une identité valide et `attendance.export` sur ce module,
   vérifiées côté serveur avant toute restitution : 401 après révocation des
   credentials, 403 après révocation du droit, 503 si le contrôle est indisponible,
   409 si la séance n'est pas admissible. Réponse CSV `Cache-Control: no-store`,
   ordre officiel et décisions P/A approuvées préservés.

7. **Cohérence métier et SQL.** Motifs de revue et finalisation désormais requis,
   comme les motifs individuels P/A et résolutions. Revue complète distincte des
   brouillons ; finalisation liée au snapshot, résultat complet et révision exacts.
   Un nouveau résultat valide invalide l'ancienne revue ; un résultat invalide ne
   remplace pas le résultat courant. Révisions périmées : 412 ; état interdit :
   409. Inconnus, ambiguïtés, doublons d'identité et non-détections restent à
   traiter humainement ; zéro visage exige une vérification manuelle motivée.
   Aucun A automatique. S01-09 examiné au commit
   `f18213680039155daa6e481f29be0c425ecef70b`, sans changer ses contraintes.

8. **Validation sémantique et HTTP.** Rejet des IDs de détection répétés, structures
   mal formées, domaines invalides et champs manquants. Cohérence contrôlée entre
   événement, job et résultat REST, y compris outcome, IDs, version et corrélation.
   Aucun nettoyage silencieux. Corrélation de requête header/body identique si les
   deux sont fournis ; erreurs 400 documentées. Fin absolue des regex d'identifiants,
   timestamps et etags corrigée contre les retours à la ligne et testée avec le
   vrai validateur JSON Schema. Résolution locale des `$ref` frontend expliquée.
   Permissions par action documentées ; créations recognition/notifications
   réservées aux services. Compatibilité Kafka R5 et producteurs stricts préservés.

9. **Régressions.** Les 32 tests S01-08 préexistants sont conservés. Les 20 nouveaux
   tests couvrent découverte autorisée/refusée/manquante, snapshot de séance,
   association photo/job, attente et polling, trois états terminaux de reconnaissance,
   reprise des revues, révisions, exports et révocations, doublons/rejeux,
   structures mal formées, cohérence des résultats, corrélation et newline IDs.
   L'adaptateur HTTP reste exclusivement synthétique et réutilise S01-02 pour
   les décisions finales et le CSV. Les 37 tests S01-02 restent inchangés.

10. **Commandes réellement exécutées.** Sous Linux/WSL, Python 3.14.4 et `.venv`
    existant ; aucune installation ni modification des verrous.

    | Commande | Résultat final |
    | --- | --- |
    | `make validate` | PASS : compilation, pins, fondation, contrats et exemples |
    | `make test` | 254 tests, OK ; aucun test ignoré |
    | `python3 -B -m unittest discover -s tests -p test_contracts.py -v` | 32 tests, OK |
    | `python3 -B -m unittest discover -s tests -p test_http_contract_workflow.py -v` | 20 tests, OK |
    | `python3 -B -m unittest discover -s tests -p test_foundation.py -v` | 3 tests, OK |
    | `python3 -B -m unittest discover -s tests -p test_attendance_acceptance.py -v` | 37 tests, OK |
    | `.venv/bin/python -B .local/check_s01_09_readonly.py` | 28 tests, OK ; PostgreSQL 18.6 |
    | `git diff --check` et `git diff --cached --check` | Aucun défaut constaté |
    | `git ls-files -u` et recherche des marqueurs de conflit | Aucun chemin non fusionné ni marqueur |

    Le contrôle PostgreSQL extrait le commit S01-09 inchangé dans un répertoire
    temporaire unique sous `.local`, puis invoque son propre harnais : cluster
    privé jetable, socket Unix privé, sans DSN utilisateur ni connexion à une base
    existante. Cluster arrêté et répertoire temporaire nettoyés par le harnais.
    Ces 28 tests vérifient le schéma de cette révision S01-09, pas la persistance
    des nouveaux brouillons ni une intégration de services.

11. **Limites.** Contrats, documentation et preuves locales synthétiques uniquement.
    Keystone, serveurs, outbox, concurrence réelle, Kafka/Swift et stockage des
    brouillons devront être implémentés et testés dans les tâches appropriées.
    Les brouillons ne doivent pas entrer dans les tables S01-09 de revues complètes ;
    leur persistance séparée nécessitera un travail ultérieur, sans affaiblir ces
    contraintes. Matrice concrète des rôles, seuils, photos multiples, fallback
    manuel, rétention et corrections après finalisation restent les décisions
    d'équipe déjà ouvertes. Le connecteur GitHub a renvoyé 404 pour la discussion
    PR #86 ; cette correction traite les constats fournis dans la demande.
    Aucune CI distante verte ou approbation R1 n'est revendiquée.

12. **Verdict.** Tous les constats bloquants R1 fournis sont traités au niveau des
    contrats et de leurs régressions locales, avec les validations réussies
    enregistrées ci-dessus. La revue R3, son commit/push manuel, puis la CI distante
    et la nouvelle revue R1 restent nécessaires.

Message de commit suggéré :

```text
fix(S01-08): resolve R1 contract findings and integrate dev
```

Réponse proposée à Abderrahmane, non publiée :

> Addressed the reported R1 findings: authorized official roster discovery,
> asynchronous upload-to-job/result discovery, resumable reviews, per-download
> module-scoped CSV authorization, and stricter recognition/correlation/ID
> validation. Prepared the non-committing merge of dev 2f65efc, preserving S01-02
> acceptance coverage and the R5 Kafka compatibility fixes. Local validation
> evidence and limitations are recorded in the review report. No commit or push
> was created; remote CI and your re-review are still pending.

Inventaire exhaustif : 62 fichiers par rapport au HEAD initial (A = ajouté, M = modifié). Les 16 fichiers de correction R1 sont les dix fichiers contracts/checker/fixtures HTTP, les deux README de services, ADR 0004, les deux nouveaux fichiers de tests et le présent rapport. Les 46 autres proviennent de dev et sont conservés.

| État | Chemin |
| --- | --- |
| M | `Makefile` |
| M | `README.md` |
| M | `contracts/README.md` |
| M | `contracts/common/v1.json` |
| M | `contracts/http/v1/attendance.openapi.json` |
| M | `contracts/http/v1/auth.openapi.json` |
| M | `contracts/http/v1/notifications.openapi.json` |
| M | `contracts/http/v1/recognition.openapi.json` |
| M | `contracts/http/v1/students.openapi.json` |
| A | `docs/decisions/0003-recognition-feasibility.md` |
| A | `docs/decisions/0004-contract-discovery.md` |
| A | `docs/domain/attendance-rules.md` |
| A | `docs/evidence/sprint-1/S01-03.md` |
| A | `docs/evidence/sprint-1/S01-04-aarch64-review.json` |
| A | `docs/evidence/sprint-1/S01-04-aarch64.json` |
| A | `docs/evidence/sprint-1/S01-04.md` |
| A | `docs/evidence/sprint-1/S01-06.md` |
| A | `docs/reviews/S01-08-r1-validation.md` |
| A | `docs/reviews/sprint-1-r4-pr.md` |
| A | `docs/security/privacy-register.json` |
| M | `docs/security/privacy.md` |
| A | `docs/security/threat-model.md` |
| M | `docs/source/traceability.md` |
| M | `docs/sprints/README.md` |
| A | `docs/sprints/S01-01-scope-and-work-packages.md` |
| A | `docs/sprints/S01-07-foundation-acceptance.md` |
| A | `infrastructure/docker/reproducibility-sample/Dockerfile` |
| A | `infrastructure/docker/reproducibility-sample/README.md` |
| A | `infrastructure/docker/reproducibility-sample/app.py` |
| A | `infrastructure/versions.toml` |
| A | `scripts/build/reproducible-sample.sh` |
| A | `scripts/checks/audit_clean_clone.py` |
| M | `scripts/checks/contracts.py` |
| A | `scripts/checks/pins.py` |
| M | `scripts/checks/validate.py` |
| A | `scripts/checks/verify_s01_01_acceptance.py` |
| M | `services/attendance/README.md` |
| M | `services/recognition/README.md` |
| A | `services/recognition/experiments/README.md` |
| A | `services/recognition/experiments/feasibility.py` |
| A | `services/recognition/experiments/models.lock.json` |
| A | `services/recognition/experiments/privacy_adapter.py` |
| A | `services/recognition/experiments/requirements.lock` |
| A | `tests/acceptance/S01-02-attendance.feature` |
| A | `tests/attendance_adapter.py` |
| A | `tests/fixtures/attendance/expected-reviewed.csv` |
| A | `tests/fixtures/attendance/official-roster.json` |
| A | `tests/fixtures/attendance/recognition-cases.json` |
| A | `tests/fixtures/attendance/review-decisions.json` |
| M | `tests/fixtures/contracts/http/invalid.json` |
| M | `tests/fixtures/contracts/http/valid.json` |
| A | `tests/fixtures/privacy/scenarios.json` |
| A | `tests/http_workflow_adapter.py` |
| A | `tests/test_attendance_acceptance.py` |
| A | `tests/test_clean_clone_audit.py` |
| M | `tests/test_foundation.py` |
| A | `tests/test_http_contract_workflow.py` |
| A | `tests/test_model_feasibility.py` |
| A | `tests/test_pins.py` |
| A | `tests/test_privacy_experiment.py` |
| A | `tests/test_reproducible_sample.py` |
| A | `tests/test_s01_01_acceptance.py` |

Utilitaires locaux créés, ignorés par Git : `.local/fix_contracts_r1.py`,
`.local/refine_contracts_r1.py`, `.local/check_s01_09_readonly.py`.
Journaux locaux ignorés : `.local/r1-final-validation.log` (254 tests, 136,990 s)
et `.local/r1-focused-validation.log` (32, 37 et 3 tests). Ces exécutions ciblées
répètent des tests du total principal ; elles ne s'additionnent pas à celui-ci.
Les 28 tests SQL correspondent à la suite S01-09 séparée.
