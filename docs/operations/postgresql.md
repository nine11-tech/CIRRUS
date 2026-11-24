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
2. `migrations/attendance/001_initial.sql`.

Cet ordre est le bootstrap local à deux schémas. Aucun des deux fichiers ne dépend
de l'autre : dans des bases séparées, chaque propriétaire applique uniquement sa
migration avec `psql -X -v ON_ERROR_STOP=1 -f CHEMIN_MIGRATION` et une connexion à
sa base neuve. La création de rôles/credentials et la configuration des connexions
de production restent au provisionnement ultérieur.

Ne jamais exécuter ces fichiers sur une base utilisateur existante. Le moyen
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

## Test local sûr

Prérequis : environnement Linux/WSL du dépôt, utilisateur non root, Python 3.12+,
GNU Make et outils serveur/client PostgreSQL (`initdb`, `pg_ctl`, `psql`). Le script
cherche d'abord le répertoire de `pg_config --bindir`, puis PATH. Le client seul
ne suffit pas. Aucune dépendance Python tierce, téléchargement ou installation
n'est réalisé. Le rapport enregistre la version exacte du serveur utilisé ;
aucune plage de compatibilité SQL ou image CPU n'est certifiée ici.

```sh
# Si les outils PostgreSQL 18 sont installés dans ce répertoire :
export PATH="/usr/lib/postgresql/18/bin:$PATH"
make validate
make test
make test-postgresql
git diff --check
```

Équivalent du test PostgreSQL : `python3 -B scripts/checks/postgresql.py`.
Le script active uniquement [la suite S01-09](../../tests/test_postgresql_schema.py).
Sans cette activation, `make test` exécute les contrôles statiques et marque les
tests d'intégration PostgreSQL comme ignorés ; ce n'est pas une preuve SQL.

Le harnais crée son propre cluster dans un répertoire temporaire privé unique
avec `initdb`. Il n'utilise aucun DSN fourni par l'utilisateur, ignore les variables
PG ambiantes et `.psqlrc`, n'ouvre aucun port TCP et utilise son propre socket Unix
privé. L'authentification trust est limitée à ce socket temporaire ; l'accès host
est rejeté. Une nouvelle base `cirrus_schema_test` est créée exclusivement dans
ce cluster. Les migrations sont appliquées puis chaque test charge les fixtures
dans une transaction qui est annulée. Les contre-exemples exigent un SQLSTATE
précis ; une erreur imprévue échoue au test.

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

Cette liste décrit les tests écrits ; les résultats effectivement obtenus doivent
être distingués ci-dessous. Les permissions Keystone, l'authenticité REST,
l'exhaustivité réelle des signalements, la concurrence, l'idempotence distribuée,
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
