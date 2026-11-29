# S01-09 — Migrations et tests PostgreSQL locaux

Le [schéma et les ERD](../architecture/postgresql-schema.md) décrivent les règles
et leurs limites. Les [migrations](../../database/apply.sql) ne contiennent aucune
donnée. Les [fixtures](../../tests/fixtures/postgresql/base.sql) sont synthétiques.
Pas de service de production, de conteneur ou de nouvelle infrastructure.

## Exécution explicite

La convention introduite ici, en l'absence de convention antérieure, est
`database/migrations/<service>/NNN_description.sql`. Pour chaque propriétaire,
appliquer les fichiers dans l'ordre numérique, une seule fois, dans une base
neuve. Chaque fichier est transactionnel et échoue au premier problème.
`database/apply.sql` utilise des chemins psql `\ir` relatifs au manifeste :

1. `migrations/students/001_initial.sql`.
2. `migrations/students/002_mutation_receipts.sql`.
3. `migrations/attendance/001_initial.sql`.

Cet ordre est le bootstrap local à deux schémas. Les migrations Students sont
indépendantes d'Attendance. En bases séparées, chaque propriétaire applique ses
fichiers dans l'ordre avec `psql -X -v ON_ERROR_STOP=1 -f CHEMIN_MIGRATION`.
Si Students est déjà en version 001, appliquer uniquement la migration additive
002, qui crée les reçus d'idempotence sans modifier les instantanés existants.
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
