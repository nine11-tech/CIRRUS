# S01-09 — Validation locale du schéma

Branche : `feat/S01-09-postgresql-schema`  
Commit de base : `06128fe7e90ad2a65d8504ed768abd58f5ffe298`  
Date de validation : **22 novembre 2026**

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