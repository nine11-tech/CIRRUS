# S01-09 — Migrations et tests PostgreSQL locaux

## S03-19 — répétition isolée de reprise

`make ha-postgresql` crée un primaire et un standby temporaires, avec réplication
physique, identifiant SCRAM généré et socket privé. Le script interrompt le
standby, attend son rattrapage, arrête le primaire et promeut manuellement le
standby. Il affiche les lignes récupérées, les LSN et le temps mesuré. Il ne
touche aucun cluster existant. Voir [les preuves S03-19](../evidence/sprint-3/S03-19.md)
pour les résultats et les limites de la réplication asynchrone. S03-23 reste
responsable de l’intégration et de l’acceptation sur l’hôte désigné.
La [préparation S03-23](s03-23-ha-preparation.md) précise le budget, le
scénario Attendance synthétique, le fencing et les preuves encore nécessaires.

## S02-06 — runner, fixtures et audit (base isolée)

`database/migrate.py` applique dans cet ordre fixe : `students/001_initial.sql`,
`attendance/001_initial.sql`, `students/002_sensitive_audit.sql`,
`students/003_enrollment_identity_truncate.sql`, puis
`students/004_mutation_receipts.sql`, puis
`attendance/002_photo_upload_outbox.sql` pour les réservations d'upload et
l'outbox `photo.stored` de S02-19, puis `recognition/001_results.sql` et
`attendance/003_service_runtime.sql`, puis `students/005_synthetic_retention.sql` et `attendance/004_synthetic_retention.sql`. Voir le [runbook S03-07](privacy-retention.md).
Enfin `notifications/001_inbox.sql` crée le schéma `notifications` (reçus, demandes,
boîte de réception, outbox, quarantaine, lettres mortes), avec les mêmes clés que
l'adaptateur SQLite local ([services/notifications](../../services/notifications/README.md#deployed-start)).
Puis `students/006_module_created_at_guard.sql` interdit toute modification de
`students.modules.created_at`, quel que soit le rôle (issue #61).
La migration Attendance 003 ajoute brouillons, reçus, audit et outbox Attendance,
sans modifier les migrations publiées ni les tables Students. Le runner
exige `--database` explicite et utilise `psql -X -1 -v ON_ERROR_STOP=1` : chaque
migration et son entrée d'historique sont atomiques. La table d'historique
`cirrus_migrations.history` contient le chemin, le SHA-256 du fichier original,
l'opération et l'horodatage. Un second passage ne change rien. Une dérive de
checksum, un schéma préexistant sans historique ou une erreur SQL arrête le
runner. Ne pas lancer deux runners simultanément sur la même base. Le manifeste
S01-09 `database/apply.sql` reste disponible pour référence historique, mais
le runner est désormais la voie approuvée pour les nouvelles bases.

Pour une base **neuve et isolée**, créée explicitement par son propriétaire :

```sh
python3 -B database/migrate.py apply --database NOM_BASE_ISOLEE
python3 -B database/migrate.py apply --database NOM_BASE_ISOLEE
make test-postgresql
```

La connexion `psql` doit être fournie via une configuration PostgreSQL locale
maîtrisée (rôle, socket et authentification) ; aucune chaîne de connexion ni
secret n'est embarqué. Pour les tests, `make test-postgresql` crée exclusivement
ses clusters et sockets temporaires privés, sans TCP ni Docker. Il faut Linux/WSL,
un utilisateur non root et `initdb`, `pg_ctl`, `psql` (PostgreSQL 18 testé ici).
`tests/fixtures/postgresql/s02_seed.sql` charge les identifiants SYN fixes, les
inscriptions, les snapshots et un changement d'inscription audité. Il est réservé
aux transactions de test annulées par `ROLLBACK` ; sa répétabilité consiste à
rejouer une transaction neuve, jamais à écraser une ligne existante. Les doublons
et clés étrangères erronées échouent selon les contraintes S01-09.

Les migrations S02-06 journalisent les UPDATE/DELETE des étudiants, modules,
inscriptions et références Swift du schéma `students`. La ligne contient le sujet
applicatif vérifié (`actor_id`), le rôle de connexion (`database_role`), l'action,
la ressource, l'heure serveur, la corrélation et seulement l'état avant/après
pour une inscription. Aucun nom, objet Swift, secret ou donnée biométrique n'y
figure. Le trigger écrit dans la même transaction ; une erreur d'audit annule la
mutation. `students.audit_context` est privé et lié au PID et à l'ID de la
transaction ; modifier `cirrus.actor_id` ou un autre paramètre de session ne peut
pas créer de contexte. Une transaction sans contexte échoue avant de modifier
les données.

L'identité d'une inscription est `(module_id, resource_id)` ; `resource_id`
reste l'ID étudiant. `module_id` est NULL pour les autres actions et pour les
anciennes lignes créées par `002`, conservées telles quelles. La migration `003`
est additive et n'altère pas le fichier ni l'empreinte de `002`. Elle refuse
`TRUNCATE` sur les quatre tables métier auditées et sur `sensitive_audit`, y
compris `TRUNCATE ... CASCADE`, via des triggers `BEFORE TRUNCATE`. Le propriétaire
ou un superutilisateur peut modifier les triggers ; cette protection exige donc
une séparation effective des rôles et des sauvegardes adaptées.

**Frontière de confiance à intégrer avec S02-04/S02-05 :** le service Students
valide le jeton Keystone et l'autorisation `students.manage` pour la ressource,
obtient le `subject_id` du résultat vérifié et non d'un en-tête utilisateur,
ouvre une transaction, appelle
`students.bind_verified_actor(subject_id, correlation_id)`, effectue la mutation
puis commit. Le rôle de service reçoit `USAGE` sur `students`, uniquement les
droits métier requis et `EXECUTE` sur cette fonction. Il ne reçoit aucun droit
d'écriture sur `audit_context` ni `sensitive_audit`. La fonction est révoquée de
`PUBLIC` ; seul le propriétaire migrateur peut accorder `EXECUTE` au rôle de
service désigné. Les connexions applicatives doivent utiliser une authentification
PostgreSQL réelle et un secret hors dépôt. Les tests privés utilisent `trust`
uniquement sur leur socket jetable. Le code Auth/Students qui prouve le sujet
Keystone n'est pas encore dans `dev` : le test du rôle de service vérifie la
persistance du sujet fourni par ce chemin de confiance, pas l'authentification
Keystone elle-même. La vue `attendance.decision_audit` reste distincte.

Une ancienne base S01-09 sans historique est refusée sans modification. Pour
l'adopter, créer **deux copies isolées** sur la même version PostgreSQL : une
copie fidèle de la base ancienne et une base de référence neuve construite avec
`database/apply.sql`. Vérifier la provenance de la référence, les propriétaires,
les grants et les données de la copie ancienne. Exécuter ensuite, uniquement
sur ces copies jetables :

```sh
python3 -B database/migrate.py baseline-s01-09 --database COPIE_ANCIENNE --reference-database REFERENCE_NEUVE
python3 -B database/migrate.py apply --database COPIE_ANCIENNE
```

La commande compare les schémas `students` et `attendance` par `pg_dump
--schema-only` (sans propriétaire ni commentaires, et hors lignes aléatoires
`\\restrict`) puis inscrit atomiquement les deux empreintes S01-09 si et seulement
si les définitions sont identiques. Une différence exige une migration corrective
explicite. La référence doit provenir des fichiers S01-09 approuvés ; la commande
ne peut pas prouver seule cette provenance ni la validité des données existantes.
**Limite de confiance non résolue :** si la cible et la référence fournie ont la
même dérive, la commande accepte cette dérive. Ne pas utiliser cette procédure
pour adopter une base partagée ou persistante avant le correctif ci-dessous et
une revue manuelle. Une référence arbitraire ne démontre pas le schéma canonique.
Le runner `apply` ne baseline jamais automatiquement. Les
lignes privées de `audit_context` ne constituent pas l'historique d'audit. Elles
contiennent néanmoins acteur, corrélation, rôle et instant de liaison pour chaque
transaction liée, sans expiration actuelle. R3 et R4 doivent approuver une durée
bornée et un opérateur de purge ; la purge doit exclure les transactions encore
actives, y compris les longues transactions, et couvrir la conservation des
sauvegardes. Aucun job DELETE n'est mis en place sans politique validée.

**Proposition d'issue de suivi — baseline (propriétaire R3, revue R5) :**
« Construire une référence S01-09 canonique dans un cluster PostgreSQL jetable
indépendant, avec les deux fichiers `001` approuvés et leurs SHA-256 ; comparer
la cible et toute référence fournie à cette construction avant d'écrire
l'historique. Refuser une dérive identique des deux côtés, une version PostgreSQL
incompatible et toute référence non vérifiée. Tester cible conforme avec données
préservées, dérive cible seule, dérive commune, historique existant et échec
partiel sans adoption. Ne jamais créer ou supprimer une base dans un cluster
partagé. »

**Proposition d'issue de suivi — rétention du contexte (propriétaire R3, revue R4) :**
« Définir durée, base légale, accès, sauvegardes et propriétaire de
`students.audit_context`. Implémenter ensuite une purge bornée des seules
transactions terminées, prouver par tests concurrents qu'une transaction active
garde son contexte et que l'audit reste atomique. »

Le rollback retire `003` puis `002` dans une transaction unique, et échoue si une
seule ligne d'audit historique existe. Il laisse les migrations initiales et
leurs données intactes. À exécuter **uniquement sur une base de test jetable** :

Après l'application de `004_mutation_receipts.sql`, le runner refuse ce rollback :
les migrations d'audit ne sont plus les dernières. Cette restriction reste
volontairement celle de S02-06 : l'existence d'une migration postérieure interdit
de retirer ses prérequis d'audit, même si l'audit est encore vide. Aucun rollback
de `004`, effacement de reçus ou réécriture d'historique n'est fourni.
Une procédure ultérieure requiert un plan de migration revu ; aucune purge
automatique ne peut rendre les clés d'idempotence réutilisables par surprise.
Les régressions vérifient le refus après `004`, les données et checksums
inchangés, ainsi que l'atomicité et la réapplication d'une `004` interrompue.

```sh
python3 -B database/migrate.py rollback-audit --database NOM_BASE_ISOLEE
python3 -B database/migrate.py apply --database NOM_BASE_ISOLEE
```

Les opérations restent dans l'historique ; le rollback puis la réapplication
ajoutent deux entrées. Si le rollback échoue, consulter le message SQL et ne pas
supprimer les lignes historiques. Tests exacts :
`CIRRUS_POSTGRES_TESTS=1 PYTHONPATH=tests python3 -B -m unittest
tests.test_postgresql_migrations_audit -v`, `make test-postgresql`,
`make validate`, `make test`, `git diff --check`. Le test d'injection d'erreur
vérifie que `psql -1` n'abandonne aucun objet partiellement créé.

Le [schéma et les ERD](../architecture/postgresql-schema.md) décrivent les règles
et leurs limites. Les [migrations](../../database/apply.sql) ne contiennent aucune
donnée. Les [fixtures](../../tests/fixtures/postgresql/base.sql) sont synthétiques.
Pas de service de production, de conteneur ou de nouvelle infrastructure.

## Exécution explicite

La convention introduite ici, en l'absence de convention antérieure, est
`database/migrations/<service>/NNN_description.sql`. Pour chaque propriétaire,
appliquer les fichiers dans l'ordre numérique, une seule fois, dans une base
neuve. Le runner applique chaque migration dans une transaction et échoue au premier problème.
`database/apply.sql` utilise des chemins psql `\ir` relatifs au manifeste :

1. `migrations/students/001_initial.sql`.
2. `migrations/attendance/001_initial.sql`.

Cet ordre est le bootstrap local à deux schémas. Les migrations Students sont
indépendantes d'Attendance. Ce bootstrap historique ne remplace pas le runner :
ne pas appliquer manuellement les migrations additionnelles sans leur
transaction et historique contrôlés. Le provisionnement de bases séparées
doit conserver le suivi par le propriétaire de chaque schéma.
Ce manifeste historique ne crée pas les reçus d'idempotence ; le runner applique
les migrations additionnelles, dont `004`, avec leur historique et checksums.
La création de rôles et la configuration des connexions de production restent
au provisionnement ultérieur.

Réserver le manifeste de bootstrap à une base de test vide. Le moyen
recommandé pour cette issue est le test isolé ci-dessous. Pour une exécution
manuelle, créer au préalable une base de test vide dédiée, vérifier que sa création
a réussi puis employer `psql -X --dbname=cirrus_s01_09_review -v ON_ERROR_STOP=1
-f database/apply.sql` depuis la racine. Le nom est illustratif, pas une base
détectée ou modifiée automatiquement. Si le schéma existe, le SQL échoue ; il
n'utilise ni DROP, ni reset, ni `IF NOT EXISTS` masquant une divergence.

Chaque service a sa transaction indépendante : une erreur dans attendance ne
supprime pas le schéma students déjà créé. Repartir d'une autre base neuve après
diagnostic. Ce bootstrap n'est pas un runner avec suivi de versions ; l'historique,
les checksums, les réexécutions idempotentes et les scripts de rollback sont S02-06.
Aucune suppression de base n'est automatisée dans le runbook.

### Sécurité de l'historique S01-09

Avant le correctif de compatibilité Kafka du 22 novembre 2026, la PR #88 a été
vérifiée ouverte et non fusionnée, au commit `80280d196dc49397b0f09ef7b108846fb01727de`.
Son descriptif et les revues décrivent uniquement des clusters de test jetables ;
l'API GitHub des déploiements ne retourne aucun enregistrement. Aucun déploiement
persistant n'est documenté dans ces sources. Les fichiers `001_initial.sql`
restent donc une proposition initiale, dont celui d'attendance est corrigé ici.
Ces vérifications ne constituent pas un inventaire de toutes les bases externes.
Le 24 novembre 2026, avant le passage de `varchar(16)` à `text`, l'API GitHub
confirme `merged_at: null` pour #88 à `f18213680039155daa6e481f29be0c425ecef70b`.
Le descriptif et les revues ne rapportent que des clusters jetables ; la liste
des déploiements GitHub est vide. Aucun usage persistant n'est documenté dans
ces sources, ce qui permet de corriger la proposition initiale.
Si une base persistante a déjà reçu cette migration, conserver son historique
et préparer une migration additive pour élargir la colonne, remplacer le CHECK
et supprimer le défaut ; ne pas réappliquer ni réécrire silencieusement `001`.

Le correctif de concurrence R4 modifie aussi les corps de `guard_session` et
`check_finalization` dans cette proposition initiale. Il n'ajoute aucune colonne
et ne change pas les signatures des fonctions. Pour une base persistante ayant
déjà appliqué l'ancien SQL, il faudrait une migration additive transactionnelle
remplaçant ces deux fonctions, après arrêt/drainage des transactions existantes.
Une ancienne finalisation n'a pas écrit la barrière parent ; le correctif ne
protège pas rétroactivement un snapshot déjà ouvert avant ce déploiement.
Aucune migration de production ni intervention sur une telle base n'est exécutée ici.

## Test local sûr

Prérequis : environnement Linux/WSL du dépôt, utilisateur non root, Python 3.12+,
GNU Make et outils serveur/client PostgreSQL (`initdb`, `pg_ctl`, `psql`). Le script
cherche d'abord le répertoire de `pg_config --bindir`, puis PATH. Le client seul
ne suffit pas. Installer les dépendances verrouillées selon le
[guide Students](../../services/students/README.md) avant de lancer la suite.
Le harnais ne télécharge et n'installe rien. Le rapport enregistre la version
exacte du serveur utilisé.

```sh
# Si les outils PostgreSQL 18 sont installés dans ce répertoire :
export PATH="/usr/lib/postgresql/18/bin:$PATH"
make validate
make test
make test-postgresql
git diff --check
```

Équivalent du test PostgreSQL : `python3 -B scripts/checks/postgresql.py`.
Le script active [la suite S01-09](../../tests/test_postgresql_schema.py) et
[l'acceptation HTTP Students](../../tests/test_postgresql_students.py).
Sans cette activation, `make test` exécute les contrôles statiques et marque les
tests d'intégration PostgreSQL comme ignorés ; ce n'est pas une preuve SQL.

Le harnais crée son propre cluster dans un répertoire temporaire privé unique
avec `initdb`. Il n'utilise aucun DSN fourni par l'utilisateur, ignore les variables
PG ambiantes et `.psqlrc`, n'ouvre aucun port TCP et utilise son propre socket Unix
privé. L'authentification trust est limitée à ce socket temporaire ; l'accès host
est rejeté. Une nouvelle base `cirrus_schema_test` est créée exclusivement dans
ce cluster. Les migrations sont appliquées au démarrage. Les cas S01-09 chargent leurs
fixtures dans des transactions annulées. Students vérifie les commits réels
avec des connexions distinctes et un serveur HTTP de test sur loopback. Les
contre-exemples S01-09 exigent un SQLSTATE précis.

Les tests de `PostgreSQLConcurrencyTests` et de `PostgreSQLFlagReviewTests`
utilisent chacun un autre cluster
jetable, dans lequel les fixtures synthétiques peuvent être commitées. Deux
connexions `psql` persistantes pilotent les transactions et une troisième vérifie
les lignes réellement persistées ou observe le blocage du verrou. Chaque connexion
a son propre PID serveur. Les tests fixent explicitement l'isolation, un
`lock_timeout` de 5 s et un `statement_timeout` de 10 s. L'observation d'un verrou
est bornée à 4 s ; le protocole de coordination attend au plus 15 s. Aucun délai
arbitraire ne décide de l'ordre des commits. Un timeout ou une perte de connexion
est un échec du test, jamais un substitut à `40001` ou `23514`.

```sh
CIRRUS_POSTGRES_TESTS=1 PYTHONPATH=tests python3 -B -m unittest -v \
  test_postgresql_schema.PostgreSQLConcurrencyTests \
  test_postgresql_schema.PostgreSQLFlagReviewTests
```

Après la finalisation commise par B, l'insertion de A échoue avec `40001` sous
REPEATABLE READ ou `23514` sous READ COMMITTED. Le test vérifie que A est en état
transactionnel avorté (`25P02`), tente son COMMIT, puis vérifie l'absence de résultat
tardif depuis une lecture indépendante. Ne pas masquer `40001` ni réessayer
l'insertion dans le même contexte ; une nouvelle transaction doit relire l'état.
Dans l'ordre inverse, le traitement accepte atomiquement un nouveau résultat
courant et avance la révision ; la finalisation qui attendait ce verrou échoue
plutôt que d'utiliser une revue périmée. La revue, les décisions humaines et les
contraintes uniques restent obligatoires.

Les tests signalement/revue couvrent les deux ordres de commit sous les deux
isolations, l'attente sur le verrou, l'annulation de chaque écriture concurrente
et la finalisation avec cinq résolutions. Une connexion ouverte après la fin des
transactions contrôle l'état de la séance, les révisions, les nombres de
signalements et de résolutions, et l'absence de signalement sans résolution dans
le résultat finalisé. Après un refus, les tests vérifient `25P02` puis annulent
explicitement la transaction.

Enfin, seul ce cluster est arrêté et son répertoire temporaire est supprimé. Si
l'arrêt échoue, le répertoire est conservé. Aucun service système, cluster existant,
base utilisateur, daemon Docker ou accès cloud n'est modifié. Si un outil manque
ou si le serveur ne démarre pas, la commande dédiée sort en erreur avec un blocage,
sans remplacer PostgreSQL par SQLite ni déclarer le test réussi.

## Couverture prévue par les tests SQL

- Initialisation fraîche, nombre de tables et absence de FK entre services.
- Étudiants/modules/inscriptions et références Swift valides ; doublons et FK invalides.
- Versions de reconnaissance compatibles `1.x.y` préservées exactement en `text`,
  y compris `1.12345678.123456` et des versions plus longues ; refus d'un autre
  majeur, des versions mal formées, des espaces/sauts de ligne, NULL et des valeurs
  omises. La version réelle doit être fournie sans défaut implicite.
- Ordre non alphabétique, noms historiques, snapshots immuables, taille et positions.
- Proposition P/NULL, aucun A automatique, refus de finalisation sans revue.
- Revue distincte de finalisation, P/A final dans l'ordre S01-02, décision individuelle motivée.
- Résolutions complètes et exclusion explicite ; échec/incomplet/zéro visage.
- Revue périmée, immutabilité après finalisation, acteurs/chronologie/corrélation.
- Métadonnées d'audit et absence de colonnes binaires, vecteurs ou payload générique.
- Résultats tardifs avec snapshots READ COMMITTED / REPEATABLE READ ; ordre inverse
  coordonné, deux finalisations concurrentes, écriture physique sans changement de
  révision métier, rollback atomique et résultat valide avant finalisation.

Cette liste décrit les tests écrits ; les résultats effectivement obtenus doivent
être distingués ci-dessous. Les permissions Keystone, l'authenticité REST,
l'exhaustivité réelle des signalements, tous les ordonnancements concurrents, l'idempotence distribuée,
la rétention et le déploiement ne sont pas testés par cette suite.

## État de validation local

Voir le [rapport S01-09](../sprints/S01-09-schema-validation.md) pour les commandes,
résultats réels et blocages. Les validations S01-09 ne remplacent pas les futurs
checkpoints PostgreSQL/services sur le PC puissant désigné.

Les [propositions R5](../architecture/postgresql-schema.md#propositions-de-provisionnement-r5-sans-implémentation)
(PostgreSQL 18.7 candidat, bases par service, rôles migrateur/application et
credentials hors Git) ne sont pas mises en œuvre par ce runbook. L'outbox,
`consumed_events`, le provisionnement Kubernetes et les jobs de migration restent
des travaux ultérieurs distincts.

### Récupération de la migration Attendance 002

Cette migration est appliquée uniquement vers l’avant. Avant de l’appliquer,
arrêter l’uploader et son dispatcher, puis sauvegarder la base et vérifier la
restauration dans une base isolée. En cas d’échec après commit, préserver une
copie de la base courante, restaurer la sauvegarde dans une autre base et
vérifier le schéma ainsi que l’historique avant de remettre la version précédente
en service. Réconcilier explicitement les objets Swift et les événements Kafka
publiés depuis la sauvegarde avant de reprendre les écritures. Ne pas supprimer
les objets ni réinitialiser les offsets automatiquement.
