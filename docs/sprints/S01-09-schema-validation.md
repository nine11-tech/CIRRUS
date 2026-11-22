# S01-09 — Validation locale du schéma

Branche : `feat/S01-09-postgresql-schema`  
Commit de base : `06128fe7e90ad2a65d8504ed768abd58f5ffe298`  
Date de validation initiale : **22 novembre 2026**

Les sections 1 à 7 conservent les preuves historiques précédant la correction
des revues R4/R5. La section 8 documente le correctif et sa nouvelle validation ;
les anciens nombres de tests ne décrivent pas la suite actuelle.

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

| Cas | Assertion SQL attendue |
| --- | --- |
| `1.0.0`, `1.1.0`, `1.10.0`, `1.0.1` | Insertion acceptée et relecture de la version exacte. |
| `1.0001.02` | Valeur numérique compatible conservée sans normalisation. |
| `1.1234567.123456` (16 caractères) | Limite acceptée et version exacte préservée. |
| `2.0.0`, `1.1`, `v1.1.0`, `1.x.0` | Rejet CHECK, SQLSTATE `23514`. |
| Chaîne vide, suffixes prerelease/build, espace initial, saut de ligne final, chiffre non ASCII | Rejet CHECK, SQLSTATE `23514`. |
| NULL explicite et colonne omise | Deux cas distincts, SQLSTATE `23502`. |
| `1.12345678.123456` (17 caractères) | Rejet de longueur, SQLSTATE `22001`. |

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
confirment les consommateurs compatibles `1.x.y` numériques ASCII. Les deux
approbations R4/R5 de #86 portent sur cette révision ; la PR reste ouverte.
La référence obsolète de l'architecture est remplacée par ce SHA. Aucun fichier
S01-08 n'est modifié et aucun de ses tests ou services n'est revendiqué exécuté
ici. Le stockage S01-09 ajoute sa borne explicite de 16 caractères, absente du
contrat consommateur ; les producteurs restent stricts sur leur version.

L'architecture et le runbook consignent les propositions R5 : PostgreSQL 18.7
candidat avec l'image épinglée de S01-06/#90, une instance et une base par
service, rôles migrateur/application séparés, credentials dans Kubernetes
Secrets ou configuration locale hors Git. Le pin a été lu avec `git show` à
`defc65ae3fc488809d6b3f6a6adfe6393fbb8794`. Aucune nouvelle exécution de cette
image ni preuve CPU n'est ajoutée. `outbox`, `consumed_events`, provisionnement
Kubernetes et jobs de migration restent des tâches/migrations ultérieures.

### Compatibilité Git, sans intégration de branches

`dev` distant vérifié : `dec8007b2674a28cf5bde3ec1e9068fa2d0f6922`.
La comparaison des chemins et l'aperçu en lecture seule
`git merge-tree --trivial-merge BASE HEAD origin/dev` ne signalent aucun conflit
avec cette révision. Son Makefile n'a pas changé depuis la base `06128fe`.

Au moment de la vérification, #90 est fermée et non fusionnée (`merged_at: null`).
L'aperçu en lecture seule contre son commit `defc65a` signale dans le Makefile
un conflit sur `.PHONY` et un second hunk entre les cibles adjacentes
`test-postgresql` et `sample-repro`. Lors d'une intégration ultérieure, conserver
les deux cibles et leurs recettes, `validate: lint pins`, et l'union :

```make
.PHONY: setup preflight lint pins test test-postgresql validate sample-repro clean
```

Aucun merge, rebase, cherry-pick, commit, push ou message GitHub n'est effectué.
Le Makefile, les contrats S01-08, le backlog et la roadmap restent inchangés.
