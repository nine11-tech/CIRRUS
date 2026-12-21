# S01-09 — Validation locale du schéma

Branche : `feat/S01-09-postgresql-schema`  
Commit de base : `06128fe7e90ad2a65d8504ed768abd58f5ffe298`  
Date de validation initiale : **22 novembre 2026**

Les sections 1 à 8 conservent les preuves historiques des validations du
22 novembre 2026. La section 9 documente la suppression du plafond de longueur
le 24 novembre 2026 ; ses résultats décrivent la suite actuelle. Les anciennes
limites de longueur et leurs rejets en section 8 ne sont plus le comportement attendu.

Le backlog et la roadmap restent inchangés.

L'[ERD](../architecture/postgresql-schema.md) et le [runbook PostgreSQL](../operations/postgresql.md) documentent le modèle de données, les contraintes, les migrations et les procédures de validation.

## 1. Résultats réellement obtenus

| Commande | Résultat |
|---|---|
| `make validate` sous WSL | **PASS** — Compilation Python, fidélité roadmap/backlog, dépendances, liens Markdown, syntaxe shell et contrôles de fondation. |
| `make test` sous WSL | **PASS** — 69 tests découverts : 47 réussis et 22 tests PostgreSQL ignorés, conformément au mode d'exécution standard. |
| `make test-postgresql` sous WSL | **PASS** — 23 tests exécutés, 23 réussis, 0 échec. PostgreSQL 18.6 utilisé avec un cluster temporaire isolé. |
| `git diff --check` | **PASS** — Aucune erreur d'espacement signalée lors de la vérification. |
| `docker version --format '{{.Server.Version}}'` | **Non disponible** lors de la vérification initiale — Aucun daemon Docker accessible. Docker n'est pas nécessaire pour les tests PostgreSQL locaux réalisés. |

**Conclusion :** les migrations et les contraintes PostgreSQL ont été testées avec succès sur une instance temporaire. Le blocage initial lié à l'absence des outils serveur PostgreSQL est résolu.

## 2. Validation PostgreSQL — 22 novembre 2026

### Environnement

| Élément | Version ou configuration |
|---|---|
| Système | Ubuntu 26.04.1 LTS sous WSL |
| Architecture | x86_64 |
| PostgreSQL | 18.6 |
| Python | 3.14.4 |
| GNU Make | 4.4.1 |
| Environnement de test | Cluster PostgreSQL temporaire isolé |
| Données | Synthétiques uniquement |

### Installation du serveur PostgreSQL

Le serveur PostgreSQL 18 a été installé avec succès :

```bash
sudo apt update
sudo apt install -y postgresql-18
```

Version vérifiée :

```text
postgres (PostgreSQL) 18.6
```

L'installation a également créé un cluster PostgreSQL système `18/main`. Ce cluster n'a pas été utilisé pour les tests S01-09.

### Commande de validation

La commande suivante a été exécutée depuis le terminal PowerShell de VS Code :

```powershell
wsl --cd "C:\Hamza\S5\Cloud Native\Mini Projet\CIRRUS" --exec bash -lc 'export PATH="/usr/lib/postgresql/18/bin:$PATH"; make test-postgresql'
```

### Résultats

```text
Ran 23 tests in 3.567s

OK
```

**Bilan :**
- 23 tests exécutés.
- 23 tests réussis.
- 0 échec.
- Aucune erreur de migration ou de contrainte signalée.

### Scénarios validés

Les tests couvrent notamment :

1. Création des tables et contraintes sur une base PostgreSQL neuve.
2. Respect des frontières entre les schémas `students` et `attendance`.
3. Validation des étudiants, modules et inscriptions.
4. Rejet des doublons et des clés étrangères invalides.
5. Conservation des snapshots officiels et de leur ordre.
6. Rejet des identifiants et statuts invalides.
7. Vérification des propositions de présence et des cas de reconnaissance incomplets.
8. Obligation de revue humaine avant finalisation.
9. Blocage des absences sans décision individuelle.
10. Blocage des finalisations comportant des anomalies non résolues.
11. Unicité de la finalisation par séance.
12. Immutabilité des données après finalisation.
13. Traçabilité des corrections et décisions d'audit.
14. Cohérence de l'export P/A avec les règles S01-02.
15. Absence de colonnes destinées au stockage des photographies ou embeddings.

Ces résultats valident le comportement SQL couvert par les tests locaux. Ils ne constituent pas une validation d'un service applicatif déployé.

## 3. Fichiers livrés

### 12 fichiers créés

**Migrations PostgreSQL**
- `database/README.md`
- `database/apply.sql`
- `database/migrations/students/001_initial.sql`
- `database/migrations/attendance/001_initial.sql`

**Architecture et documentation**
- `docs/architecture/postgresql-schema.md`
- `docs/decisions/0003-postgresql-schema.md`
- `docs/operations/postgresql.md`
- `docs/sprints/S01-09-schema-validation.md`

**Tests et fixtures**
- `scripts/checks/postgresql.py`
- `tests/test_postgresql_schema.py`
- `tests/fixtures/postgresql/base.sql`
- `tests/fixtures/postgresql/review.sql`

### 5 fichiers modifiés

- `Makefile` : ajout de la commande `test-postgresql`.
- `docs/architecture/overview.md` : liens vers le schéma et le runbook.
- `services/students/README.md` : documentation des migrations du service Students.
- `services/attendance/README.md` : documentation des migrations du service Attendance.
- `tests/integration/README.md` : instructions d'activation des tests SQL.

## 4. Architecture et intégrité des données

Le modèle PostgreSQL proposé comporte **17 tables** :

- 6 tables pour le domaine `students`.
- 11 tables pour le domaine `attendance`.

Les migrations sont séparées par service et utilisent des transactions SQL.

Les principales contraintes comprennent :

- Clés primaires et étrangères locales.
- Contraintes `NOT NULL`, `UNIQUE` et `CHECK`.
- Prévention des enregistrements dupliqués.
- Préservation des snapshots officiels.
- Distinction entre proposition, revue et finalisation.
- Traçabilité des décisions et corrections.
- Références aux objets Swift sans stockage des photographies.
- Absence de clés étrangères entre bases appartenant à des services différents.

Les validations SQL démontrent les comportements vérifiés par les scénarios de test.

## 5. Compatibilité avec S01-02 et S01-08

Les branches de référence ont été consultées en lecture seule :

- **S01-02 — Business Rules and P/A Acceptance Specification** : règles de présence, revue humaine, absences et export officiel.
- **S01-08 — OpenAPI and Kafka Contracts** : identifiants, snapshots, événements, propositions, revues et finalisations.

Les fixtures PostgreSQL utilisent les identifiants synthétiques et l'ordre officiel prévus par S01-02.

La compatibilité a été étudiée au niveau du modèle et des données de test. Elle devra encore être confirmée lors de l'intégration des services.

Aucune fusion, aucun cherry-pick et aucun rebase des branches S01-02 et S01-08 n'ont été nécessaires.

## 6. Limites et décisions en attente

Malgré la réussite des tests PostgreSQL, les éléments suivants restent hors périmètre :

- Déploiement des microservices en production.
- Intégration réelle avec Kafka, Swift et Keystone.
- Validation des autorisations au niveau applicatif.
- Tests de charge, de haute disponibilité et de reprise après incident.
- Validation complète de l'intégration entre les services.

Les décisions d'architecture suivantes nécessitent toujours confirmation :

| Responsable | Décisions à confirmer |
|---|---|
| R1 et R4 | Règles de revue humaine, snapshots et corrections |
| R4 | Confidentialité et conservation des données liées à la reconnaissance |
| R5, avec R3 et R4 | Version PostgreSQL cible, rôles et provisionnement |
| Équipe | Compatibilité finale entre S01-02, S01-08 et S01-09 |

## 7. Conclusion

**Statut de validation locale : PASS**

La tâche S01-09 dispose désormais :

- D'un ERD PostgreSQL documenté.
- De deux migrations SQL versionnées et indépendantes.
- De 17 tables réparties entre Students et Attendance.
- De fixtures synthétiques.
- D'une suite de tests exécutée sur PostgreSQL 18.6.
- De 23 tests PostgreSQL réussis sans échec.
- D'une documentation permettant de reproduire la validation locale.

**Le blocage technique PostgreSQL est résolu.**

La livraison peut être soumise à une Pull Request pour revue. La validation locale ne remplace toutefois pas l'approbation des responsables R1/R4/R5 ni les futures vérifications d'intégration.

La clôture définitive de S01-09 reste conditionnée à la revue du pair et aux validations d'équipe applicables.

## 8. Correctif des revues R4/R5 — 22 novembre 2026

Preuve historique : le `varchar(16)` et le rejet à 17 caractères décrits dans
cette section ont été remplacés par `text` et une relecture exacte en section 9.

### Périmètre et sécurité de migration

État initial : branche `docs/S01-02-attendance-spec`, arbre propre. Passage
explicite à la branche existante demandée `feat/S01-09-postgresql-schema`,
HEAD `80280d196dc49397b0f09ef7b108846fb01727de`, identique à sa référence distante.
La [PR #88](https://github.com/nine11-tech/CIRRUS/pull/88) a été vérifiée ouverte,
non fusionnée (`merged_at: null`). Son descriptif et les deux revues rapportent
uniquement des tests jetables ; l'API des déploiements GitHub est vide. Aucun
déploiement persistant n'est documenté dans ces sources. L'édition du schéma
initial proposé est donc retenue. Si une base persistante a déjà appliqué `001`,
une migration additive est nécessaire, comme indiqué dans le runbook.

La correction se limite à `recognition_results.schema_version` :

```sql
schema_version varchar(16) NOT NULL
CHECK (schema_version ~ '^1\.[0-9]+\.[0-9]+$')
```

Le défaut `1.0.0` est supprimé : la version reçue doit être fournie explicitement
et reste inchangée en base. La fixture synthétique et les trois inserts des
anciens tests fournissent désormais explicitement `1.0.0`. Aucun autre CHECK,
FK, trigger ou contrôle de revue/finalisation n'est affaibli. Les 23 tests
existants sont conservés.

### Régressions ajoutées sur PostgreSQL réel

Cinq méthodes de test supplémentaires, avec sous-cas :

| Cas | Assertion SQL historique au 22 novembre 2026 |
| --- | --- |
| `1.0.0`, `1.1.0`, `1.10.0`, `1.0.1` | Insertion acceptée et relecture de la version exacte. |
| `1.0001.02` | Valeur numérique compatible conservée sans normalisation. |
| `1.1234567.123456` (16 caractères) | Ancienne limite acceptée et version exacte préservée. |
| `2.0.0`, `1.1`, `v1.1.0`, `1.x.0` | Rejet CHECK, SQLSTATE `23514`. |
| Chaîne vide, suffixes prerelease/build, espace initial, saut de ligne final, chiffre non ASCII | Rejet CHECK, SQLSTATE `23514`. |
| NULL explicite et colonne omise | Deux cas distincts, SQLSTATE `23502`. |
| `1.12345678.123456` (17 caractères) | Ancien rejet de longueur, SQLSTATE `22001` ; attente remplacée par l'acceptation en section 9. |

Le harnais existant crée un cluster privé avec `initdb`, sans TCP ni connexion à
une base existante ; les transactions de fixtures sont annulées et le cluster
est arrêté puis supprimé à la sortie. Aucun changement du harnais n'est requis.

### Résultats réellement exécutés après correction

Environnement mesuré : Ubuntu 26.04.1 LTS sous WSL, x86_64, Python 3.14.4,
PostgreSQL **18.6 (Ubuntu 18.6-0ubuntu0.26.04.1)**. Les outils de
`/usr/lib/postgresql/18/bin` ont été placés en tête de PATH. Depuis la racine
du dépôt sous PowerShell, les trois cibles ont été exécutées successivement :

```powershell
wsl --exec env PATH=/usr/lib/postgresql/18/bin:/usr/local/bin:/usr/bin:/bin make validate test test-postgresql
git diff --check
```

| Commande | Résultat du correctif |
| --- | --- |
| `make validate` | **PASS** — compilation, fidélité roadmap/backlog, dépendances, liens Markdown, syntaxe shell et configuration par défaut. |
| `make test` | **PASS** — 74 tests découverts en 91.437 s : 47 réussis, 27 tests PostgreSQL ignorés volontairement, aucun échec. |
| `make test-postgresql` | **PASS** — 28 tests réussis en 9.339 s : 27 tests d'intégration PostgreSQL et 1 contrôle statique des migrations ; aucun échec ni test ignoré. |
| `git diff --check` | **PASS** — aucune erreur d'espacement. |

Les cinq nouvelles méthodes de régression et les 23 tests préexistants ont
réussi. Les cas NULL et omis échouent bien avec `23502`, les versions invalides
avec `23514`, le dépassement de longueur avec `22001` ; chaque valeur acceptée
est relue à l'identique. Le cluster jetable est nettoyé par le harnais. Aucune
base utilisateur n'est modifiée. Ces résultats ne valent pas exécution de
l'image PostgreSQL 18.7 candidate ni validation d'intégration Kafka/Keystone/Swift.

### Contrats et propositions de provisionnement

`git ls-remote origin refs/pull/86/head` retourne
`8158da82f2103d9f86f757d535de8b94a89f486a`. Les lectures `git show` de
`contracts/README.md` et `contracts/kafka/consumer-v1.policy.schema.json`
confirment les consommateurs compatibles `1.x.y` numériques ASCII. La référence
de compatibilité a été vérifiée à ce SHA le 22 novembre 2026. Aucun fichier
S01-08 n'a été modifié et aucun de ses tests ou services n'a été exécuté lors de
cette validation historique. Le stockage avait encore une borne de 16 caractères,
absente du contrat consommateur : ce défaut est corrigé en section 9.

L'architecture et le runbook consignent les propositions R5 : PostgreSQL 18.7
candidat avec l'image épinglée de S01-06, une instance et une base par
service, rôles migrateur/application séparés, credentials dans Kubernetes
Secrets ou configuration locale hors Git. La référence du manifeste est corrigée
vers [PR #91](https://github.com/nine11-tech/CIRRUS/pull/91), commit
`932e0bfe9ae85d093582b5ea634a4fd8cd2b8119`, lu avec `git show` le 24 novembre 2026 ;
le digest est inchangé. Aucune exécution locale de cette image ni preuve CPU
n'est ajoutée. `outbox`, `consumed_events`, provisionnement
Kubernetes et jobs de migration restent des tâches/migrations ultérieures.

### Compatibilité Git, sans intégration de branches

`dev` distant vérifié : `dec8007b2674a28cf5bde3ec1e9068fa2d0f6922`.
La comparaison des chemins et l'aperçu en lecture seule
`git merge-tree --trivial-merge BASE HEAD origin/dev` ne signalent aucun conflit
avec cette révision. Son Makefile n'a pas changé depuis la base `06128fe`.

L'aperçu actualisé contre `origin/dev` est consigné en section 9, avec les
conflits liés aux changements S01-06 et S01-02 intégrés depuis cette vérification.

Aucun merge, rebase, cherry-pick, commit, push ou message GitHub n'est effectué.
Le Makefile, les contrats S01-08, le backlog et la roadmap restent inchangés.

## 9. Suppression du plafond de version — 24 novembre 2026

### État initial et sécurité de migration

Branche vérifiée : `feat/S01-09-postgresql-schema`, commit de départ
`f18213680039155daa6e481f29be0c425ecef70b`. Arbre initial propre, aucun
`MERGE_HEAD`, aucun changement de branche. AGENTS.md, CONTRIBUTING.md, le brief,
les critères de la roadmap et les fichiers S01-09 ont été lus avant modification.

L'API GitHub a confirmé pour #88 `merged_at: null` et le même commit de tête.
Le descriptif et les revues ne rapportent que des clusters jetables ; la liste
des déploiements est vide. Aucun usage persistant n'est documenté dans ces
sources : l'édition de la proposition initiale est retenue. Cette vérification
ne constitue pas un inventaire des bases externes ; si `001` a été appliquée
sur une base persistante, son historique doit rester intact et le changement
doit être porté par une migration additive.

### Correction et régressions PostgreSQL

Seul le type de `attendance.recognition_results.schema_version` change :

```sql
schema_version text NOT NULL
CHECK (schema_version ~ '^1\.[0-9]+\.[0-9]+$')
```

La version reçue reste obligatoire et sans défaut implicite. Le CHECK de majeur
compatible reste identique ; aucune autre contrainte, FK ou fonction n'est modifiée.
Le test qui attendait `22001` pour une version compatible de 17 caractères est
remplacé par un test de conservation exacte des versions longues. Le nombre de
méthodes reste inchangé ; les sous-cas de régression sont enrichis.

| Cas testés | Résultat réel |
| --- | --- |
| `1.0.0`, `1.1.0`, `1.10.0`, `1.0.1`, `1.0001.02`, `1.1234567.123456` | Acceptés, relecture exacte. |
| `1.12345678.123456`, `1.123456789.123456789`, `1.` suivi de 64 zéros puis `.0002` | Acceptés, relecture exacte ; 17, 21 et 71 caractères, sans normalisation des zéros. |
| `2.0.0`, `0.9.0`, `1.1`, `v1.1.0`, `1.x.0`, chaîne vide | Rejet CHECK `23514`. |
| `1.1.0-beta`, `1.1.0-rc1`, `1.1.0+build`, `1.١.0` | Rejet CHECK `23514`. |
| Espace initial/final, tabulation finale, LF initial/interne/final, CRLF final | Rejet CHECK `23514`. |
| NULL et colonne omise | Deux rejets NOT NULL `23502`. |

Les fixtures existantes restent inchangées, avec `1.0.0` explicitement fourni.
Les tests des frontières Students/Attendance, des snapshots immuables, de la revue
humaine P/A, des références Swift et de l'audit continuent de réussir.

### Environnement et résultats exécutés

Ubuntu **26.04.1 LTS** sous WSL, **x86_64**, Python **3.14.4**, PostgreSQL
**18.6 (Ubuntu 18.6-0ubuntu0.26.04.1)**. Outils serveur dans
`/usr/lib/postgresql/18/bin`. Depuis la racine du dépôt sous PowerShell :

```powershell
wsl --exec env PATH=/usr/lib/postgresql/18/bin:/usr/local/bin:/usr/bin:/bin make validate test test-postgresql
git diff --check
```

| Commande | Résultat du 24 novembre 2026 |
| --- | --- |
| `make validate` | PASS — compilation, roadmap/backlog, dépendances, liens Markdown, syntaxe shell et configuration par défaut. |
| `make test` | PASS — 74 tests découverts en 42.812 s : 47 réussis, 27 ignorés volontairement, 0 échec, 0 erreur. |
| `make test-postgresql` | PASS — 28 tests réussis en 4.640 s : 27 tests d'intégration et 1 contrôle statique ; 0 échec, 0 erreur, 0 test ignoré. |
| `git diff --check` | PASS — aucune erreur d'espacement. |

Le harnais existant initialise et nettoie son cluster privé sans TCP, ignore les
connexions PG ambiantes et annule les transactions de fixtures. Aucun cluster
système ou base persistante n'est utilisé. Aucun test local PostgreSQL 18.7,
image conteneur ou arm64 n'est revendiqué.

### Accord Kafka/PostgreSQL vérifié

`git ls-remote` a confirmé S01-08 / #86 à
`c625075429c2c25955512ebb3905ff7439a3458b`. Le README, la politique consommateur,
`scripts/checks/contracts.py` et `tests/test_contracts.py` ont été inspectés
par `git show`. La définition `Version` impose une chaîne `1.x.y` avec chiffres
ASCII, sans maximum de longueur. Le producteur conserve son contrat strict.

Une vérification complémentaire a chargé en mémoire, depuis ce commit Git, le
véritable `validate_consumer_event`, les schémas et la fixture synthétique
`recognition.completed`. Chaque version ci-dessus a été soumise au validateur
Kafka puis aux assertions PostgreSQL dans un second cluster jetable. Résultat :
**28 cas concordants**, soit **9 acceptés avec relecture exacte** et **19 rejetés**,
NULL et omission compris. Le validateur Kafka ne modifie pas les événements
acceptés. Ce contrôle ciblé n'est pas une exécution complète de la suite S01-08.
Aucun fichier de contrat ni de test S01-08 n'a été écrit ou modifié.

### Documentation R5 et limites d'intégration

L'architecture et ce rapport référencent le manifeste S01-06 de
[PR #91](https://github.com/nine11-tech/CIRRUS/pull/91) au commit vérifié
`932e0bfe9ae85d093582b5ea634a4fd8cd2b8119`. Le digest PostgreSQL 18.7 candidat
est inchangé. Les mentions de statut vivant des revues/PR sont remplacées par
des preuves datées ; les résultats historiques du 22 novembre sont conservés
et distingués du comportement corrigé. Le runbook et l'ERD décrivent `text`.

Dernier `dev` distant vérifié par `git ls-remote` :
`2f65efc498c8ad94cec05f1154488b52e57779d2`, identique à `origin/dev` local.
L'aperçu en lecture seule a utilisé :

```sh
git merge-tree --trivial-merge 06128fe7e90ad2a65d8504ed768abd58f5ffe298 HEAD origin/dev
```

Il signale des conflits potentiels dans **Makefile** (`.PHONY`, cibles adjacentes
`test-postgresql` / `sample-repro`) et **services/attendance/README.md** (ajouts
S01-09 / S01-02 au même emplacement). Les fichiers modifiés par ce correctif ne
changent pas ces zones. Lors de l'intégration ultérieure, conserver les deux
cibles, leurs recettes, `validate: lint pins` et les deux références documentaires.
Union attendue de `.PHONY` :

```make
.PHONY: setup preflight lint pins test test-postgresql validate sample-repro clean
```

Cet aperçu ne remplace pas une validation d'intégration. Aucune fusion ou
résolution de conflit n'a été appliquée. Aucun commit, push, rebase, nouvelle PR,
commentaire ou revue GitHub n'a été effectué. Provisionnement, Kubernetes,
outbox et idempotence restent hors périmètre, comme l'intégration réelle des
services Kafka/Keystone/Swift et les futurs essais sur le PC puissant désigné.

## 10. Course de finalisation R4 et fusion préparée — 24 novembre 2026

### Révisions et reproduction avant correctif

Départ vérifié : `feat/S01-09-postgresql-schema`, HEAD
`ba83e7387dd2026ffa5ded3102bfe69b3ecd246c`, arbre propre, aucune fusion ni rebase.
`git fetch origin dev` a confirmé
`2f65efc498c8ad94cec05f1154488b52e57779d2`.

Le premier essai a utilisé le SQL de départ inchangé sur PostgreSQL 18.6.
A ouvre REPEATABLE READ et lit la séance revue non finalisée ; B insère la
finalisation humaine et COMMIT ; A insère un résultat tardif et COMMIT. Une
lecture indépendante retrouve **1 résultat tardif**, sans erreur SQL : le bug
est reproduit. Le test READ COMMITTED refuse déjà ce résultat avec `23514`.
Le même SQL historique, extrait du SHA de départ dans une copie temporaire, a
aussi reproduit la ligne interdite sur PostgreSQL 18.7. Le nouveau test RR
échoue contre ce SQL avec `(SQLSTATE=None, count=1)` : échec attendu prouvant
qu'il détecte le défaut initial, distinct d'un échec de connexion ou de préparation.

### Correction minimale et tests à connexions indépendantes

La première finalisation, après validation de la revue et de la chronologie,
exécute `UPDATE attendance.sessions SET revision = revision` sur la ligne déjà
verrouillée. `guard_session` autorise cette écriture sans changement de valeur
avant finalisation, tout en conservant les contrôles sur les changements réels
et l'immuabilité après finalisation. Une nouvelle version physique de ligne est
créée ; un test vérifie le changement de `xmin` et la conservation des révisions
métier et de revue à 3. Les contraintes uniques continuent de rejeter les doublons.
La barrière et l'insertion sont dans la même transaction ; un rollback ne laisse
ni finalisation ni version parent visible. Aucun champ d'état redondant, nouvelle
table, privilège ou récursion de trigger n'est ajouté.

Les huit méthodes de `PostgreSQLConcurrencyTests` utilisent de vrais processus
`psql` persistants avec PID serveur distinct. Pour les résultats tardifs, la
troisième connexion est ouverte après le COMMIT tenté par A. Pour l'ordre inverse,
`pg_blocking_pids` prouve que B attend le verrou de A avant de libérer A.
Les limites sont 5 s pour le verrou, 10 s pour une instruction, 4 s pour observer
le blocage et 15 s pour le marqueur de coordination. Les timeouts, fermetures de
connexion et SQLSTATE inattendus échouent au test.

| Scénario | Résultat corrigé, sur 18.6 et 18.7 |
| --- | --- |
| A ancien snapshot RR, B finalise puis COMMIT, A insère puis tente COMMIT | `40001`, transaction A avortée (`25P02`), 0 résultat tardif depuis une nouvelle connexion. |
| Même séquence READ COMMITTED | `23514`, transaction avortée, 0 résultat tardif. |
| Reconnaissance valide avant finalisation | Insertion et COMMIT acceptés ; version longue préservée. |
| Traitement du nouveau résultat courant d'abord, finaliseur RC bloqué | Après COMMIT du résultat et de la révision, ancienne revue refusée avec `23514`, aucune finalisation. |
| Même ordre inverse avec ancien snapshot RR du finaliseur | `40001`, aucune finalisation périmée. |
| Deux finalisations RC concurrentes | Attente observée, une seule finalisation et six décisions humaines ; seconde insertion refusée avec `23505`. |
| Barrière physique sans changement métier | `xmin` change, révisions séance/revue inchangées ; modification après finalisation refusée. |
| Finalisation annulée | `xmin` d'origine visible, séance encore revue et nouvelle reconnaissance autorisée. |

Un `40001` est un refus sûr, pas une réussite à masquer. L'appelant doit abandonner
la transaction ; un éventuel nouvel essai repart d'un nouvel état et ne rejoue pas
l'insertion seule. Les règles humaines S01-02, les 17 tables, les FK locales,
les snapshots immuables, l'audit et les versions Kafka `1.x.y` en `text` restent
validés par les tests préexistants.

### Intégration réelle de dev sans commit

Commande exécutée : `git merge --no-commit --no-ff origin/dev`.
Deux fichiers ont présenté des conflits, inspectés à leurs trois étapes Git :

- **Makefile** : union de `.PHONY`, conservation de `test-postgresql` et de sa
  recette, ajout de `pins`, `sample-repro` et `validate: lint pins` provenant de dev ;
  setup, preflight, lint, test et clean conservés. Ce dev ne contient pas encore
  les cibles Compose ou de validation des contrats S01-08 ; aucune n'est inventée.
- **services/attendance/README.md** : conservation complète des références aux
  règles S01-02 et de leur statut, ainsi que des références SQL/ERD S01-09.

Les autres apports de dev sont conservés sans réécriture. Les corrections Kafka
de S01-09 ne sont pas annulées. Aucun chemin non fusionné ni marqueur de conflit
ne reste. HEAD reste le SHA de départ ; MERGE_HEAD vaut le SHA dev ci-dessus.
Le résultat est préparé pour le commit manuel de R3 ; aucun commit, rebase, push,
commentaire ou revue GitHub n'a été effectué.

### Commandes et résultats exécutés sur le résultat intégré

Ubuntu WSL x86_64, Python 3.14.4. Outils natifs PostgreSQL
**18.6 (Ubuntu 18.6-0ubuntu0.26.04.1)** dans `/usr/lib/postgresql/18/bin` :

```sh
PATH=/usr/lib/postgresql/18/bin:/usr/local/bin:/usr/bin:/bin make validate test test-postgresql
PYTHONPATH=tests python3 -B -m unittest test_attendance_acceptance test_foundation -v
```

Le second environnement utilise exactement
`postgres:18.7-trixie@sha256:eb63372c1e05c755f55fa30cbd07aecc443676fc6c0fa90b9002d01537841e1a`,
**18.7 (Debian 18.7-1.pgdg13+5)**, dans un conteneur jetable sans réseau ni port
publié, limité à 512 Mio. Le dépôt est monté en lecture seule. Des wrappers de
transport temporaires `docker exec` pour `pg_config`, `initdb`, `pg_ctl` et `psql`
permettent d'exécuter le véritable `make test-postgresql`, sans mock SQL, contre
les binaires 18.7 et ses propres clusters temporaires. Ces wrappers ne sont pas
un backend Docker permanent ajouté au dépôt. Le conteneur, son volume anonyme et
son répertoire privé sont supprimés ; aucune ressource préexistante n'est supprimée.

| Commande / environnement | Découverts | Réussis | Ignorés | Échecs / erreurs |
| --- | ---: | ---: | ---: | ---: |
| `make validate`, intégré | sans objet | PASS | sans objet | 0 |
| `make test`, intégré | 238 | 203 | 35, intégration PostgreSQL opt-in | 0 / 0 |
| `make test-postgresql`, natif 18.6 | 36 | 36 | 0 | 0 / 0 |
| `make test-postgresql`, image 18.7 exacte | 36 | 36 | 0 | 0 / 0 |
| Suite ciblée `PostgreSQLConcurrencyTests`, image 18.7 | 8 | 8 | 0 | 0 / 0 |
| S01-02 ciblé + Foundation | 40 | 40 (37 + 3) | 0 | 0 / 0 |
| `git diff --check`, `git diff --cached --check` | sans objet | PASS | sans objet | 0 |

Les suites 36 incluent 35 tests PostgreSQL réels et un contrôle statique. Les
comptes ci-dessus ne s'additionnent pas : les suites ciblées recouvrent des tests
de la découverte complète. Les 35 skips de `make test` ne constituent pas une
preuve SQL ; la commande dédiée les a tous exécutés séparément sur les deux versions.
Les échecs de reproduction de l'ancien SQL sont attendus et ne sont pas des
échecs de la révision corrigée. Aucune ancienne CI n'est utilisée comme preuve.

### Portée et compatibilité de migration

Modifications propres : migration Attendance, harnais PostgreSQL, tests SQL,
architecture SQL, runbook, présent rapport et les deux résolutions de conflit.
Students, le manifeste de migrations et les fixtures SQL sont inchangés.
La fusion apporte aussi les fichiers versionnés de dev ; ils restent inclus dans
l'index pour le commit manuel de fusion.

Cette correction concerne la proposition initiale pour bases neuves. Si l'ancien
`001` a été appliqué sur une base persistante, préserver son historique et prévoir
une migration additive remplaçant les deux fonctions, avec drainage des transactions
existantes ; aucune intervention de ce type n'est exécutée ici. Les tests ne
certifient ni tous les ordonnancements multi-séances, ni un déploiement, des rôles
de production, la charge, la HA ou arm64. Keystone reste propriétaire des droits.

### Inventaire du résultat indexé

51 chemins : 8 fichiers retouchés pour S01-09 ou la résolution des conflits,
et 43 autres chemins apportés sans réécriture par la fusion de dev.
`A` désigne un ajout par rapport au HEAD initial ; `M`, une modification.

```text
M	Makefile
M	README.md
M	database/migrations/attendance/001_initial.sql
M	docs/architecture/postgresql-schema.md
A	docs/decisions/0003-recognition-feasibility.md
A	docs/domain/attendance-rules.md
A	docs/evidence/sprint-1/S01-03.md
A	docs/evidence/sprint-1/S01-04-aarch64-review.json
A	docs/evidence/sprint-1/S01-04-aarch64.json
A	docs/evidence/sprint-1/S01-04.md
A	docs/evidence/sprint-1/S01-06.md
M	docs/operations/postgresql.md
A	docs/reviews/sprint-1-r4-pr.md
A	docs/security/privacy-register.json
M	docs/security/privacy.md
A	docs/security/threat-model.md
M	docs/source/traceability.md
M	docs/sprints/README.md
A	docs/sprints/S01-01-scope-and-work-packages.md
M	docs/sprints/S01-09-schema-validation.md
A	infrastructure/docker/reproducibility-sample/Dockerfile
A	infrastructure/docker/reproducibility-sample/README.md
A	infrastructure/docker/reproducibility-sample/app.py
A	infrastructure/versions.toml
A	scripts/build/reproducible-sample.sh
A	scripts/checks/pins.py
M	scripts/checks/postgresql.py
M	scripts/checks/validate.py
A	scripts/checks/verify_s01_01_acceptance.py
M	services/attendance/README.md
M	services/recognition/README.md
A	services/recognition/experiments/README.md
A	services/recognition/experiments/feasibility.py
A	services/recognition/experiments/models.lock.json
A	services/recognition/experiments/privacy_adapter.py
A	services/recognition/experiments/requirements.lock
A	tests/acceptance/S01-02-attendance.feature
A	tests/attendance_adapter.py
A	tests/fixtures/attendance/expected-reviewed.csv
A	tests/fixtures/attendance/official-roster.json
A	tests/fixtures/attendance/recognition-cases.json
A	tests/fixtures/attendance/review-decisions.json
A	tests/fixtures/privacy/scenarios.json
A	tests/test_attendance_acceptance.py
M	tests/test_foundation.py
A	tests/test_model_feasibility.py
A	tests/test_pins.py
M	tests/test_postgresql_schema.py
A	tests/test_privacy_experiment.py
A	tests/test_reproducible_sample.py
A	tests/test_s01_01_acceptance.py
```

## PR #88 — Signalements concurrents avec la revue

Le défaut est reproduit sur PostgreSQL 18.6 au commit `7d0b092`, avec deux
connexions et un observateur ouvert après les commits. Le résultat synthétique
déclare cinq détections et démarre avec quatre signalements. La révision métier
3 est installée avant les transactions pour isoler l'effet des écritures de
signalement et de revue.

| Ordre sous REPEATABLE READ | SQLSTATE avant correction | État persisté avant correction |
| --- | --- | --- |
| Cinquième signalement validé avant la revue et la finalisation | `00000` pour les écritures et les deux commits | `finalized`, révision 3, revue de révision 3, 5 signalements, 4 résolutions, 1 finalisation |
| Revue validée avant l'ajout du cinquième signalement | `00000` pour les écritures et les deux commits | `reviewed`, révision 3, revue de révision 3, 5 signalements, 4 résolutions, 0 finalisation |

Le verrou de séance seul n'invalidait pas le snapshot REPEATABLE READ. Le
trigger `guard_evidence` écrit désormais une nouvelle version physique de la
ligne parent pour chaque insertion de signalement ou de revue admise par les
contrôles existants. L'instruction `SET revision = revision` préserve la
révision métier. L'UPDATE est atomique avec l'insertion et la barrière de
finalisation existante continue de protéger contre les résultats tardifs.

| Ordre | REPEATABLE READ | READ COMMITTED | État persisté après correction |
| --- | --- | --- | --- |
| Signalement avant revue | `40001` à l'insertion de la revue | `23514` à la finalisation avec seulement quatre résolutions | `review_required`, révision 3, aucune revue, 5 signalements, 0 résolution, 0 finalisation |
| Revue avant signalement | `40001` à l'insertion du signalement | `23514` à l'insertion du signalement | `reviewed`, révision 3, revue de révision 3, 4 signalements, 4 résolutions, 0 finalisation |

Le premier commit réussit dans chaque scénario corrigé. La transaction refusée
retourne ensuite `25P02` à une nouvelle instruction, puis est annulée. La suite
`PostgreSQLFlagReviewTests` vérifie aussi le blocage réel sur le parent, le rollback
des deux types d'écriture et une finalisation avec cinq signalements résolus. Une
lecture indépendante vérifie que chaque signalement du résultat finalisé a une
résolution dans la revue choisie. Trois des neuf tests échouent sur le schéma
d'origine, dont les deux scénarios ci-dessus et la revue REPEATABLE READ bloquée
derrière l'insertion du signalement.
