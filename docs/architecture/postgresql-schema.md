# S01-09 — ERD et schéma PostgreSQL

S03-07 adds owner-local `retention_jobs` and `retention_audit` in Students and
Attendance through new additive migrations. No initial migration or cross-service
boundary changes. Expired synthetic object references are removed only after
observed Swift API absence; retained intents and audit survive cleanup. Attendance
photo deletion has a transaction-local expiry/absence guard, with review and
finalization evidence preserved. See [ADR 0006](../decisions/0006-synthetic-retention.md)
and the [runbook](../operations/privacy-retention.md).

Statut : proposition R3, données synthétiques uniquement. Le registre ci-dessous
identifie les responsables des décisions à confirmer. Ce travail définit le
stockage et ses contraintes. S02-05 réutilise ce schéma pour le
[service Students](../../services/students/README.md) et ajoute une table de
reçus d'idempotence dans le schéma Students.

S03-01 réutilise les tables et contraintes Attendance publiées sans les réécrire.
La migration additive `attendance/003_service_runtime.sql` ajoute
`mutation_receipts`, `result_receipts`, `review_drafts`, `draft_decisions`,
`draft_resolutions`, `audit_log` et `finalization_outbox`, avec colonnes typées uniquement.
Les brouillons restent séparés des revues complètes ; finalisation, audit,
événement et reçu sont transactionnels. Le snapshot est vérifié par REST Students,
jamais copié par une requête interservice. Voir l'[ADR 0006](../decisions/0006-attendance-runtime.md)
et le [runbook Attendance](../../services/attendance/README.md).

Sources : [brief](../source/requirements.txt),
[roadmap canonique](../../roadmap.html#s01-09), [backlog](../sprints/backlog.json),
[architecture](overview.md), [confidentialité](../security/privacy.md),
[ADR 0003](../decisions/0003-postgresql-schema.md).

Critères exacts de S01-09, R3 avec soutien R4, dépendance S01-02 :

- « Apply migrations to a fresh local PostgreSQL instance and check roster constraints ».
- « The schema has no column for photo bytes — only Swift object references ».

## Propriété et copie des références

`students` possède étudiants, modules, inscriptions, snapshots officiels et
métadonnées Swift des photos de référence. `attendance` possède séances, références
aux photos de séance, rapprochements, revues et finalisations. Chaque service
applique ses migrations dans l'ordre dans sa propre base. Aucun FK, trigger ou vue
n'accède à l'autre schéma. Les rôles de déploiement seront propres à chaque
service ; ce bootstrap ne crée ni rôles globaux, ni identités, ni mots de passe.
L'accès PUBLIC aux schémas est révoqué. Le provisionnement devra donner à chaque
rôle uniquement USAGE et les droits nécessaires sur son schéma, sans propriété
DDL, TRUNCATE, désactivation des triggers ou droits sur le schéma voisin.
Ce travail ne démontre pas encore l'isolation des rôles de production.

`attendance.roster_snapshots` et `attendance.roster_rows` sont une copie locale
immuable de la réponse REST autorisée de `students`. Les IDs externes n'ont pas de
FK vers une base étrangère. Le futur service vérifie module, snapshot, version,
provenance, noms et ordre avant de les enregistrer dans une transaction. La base
garantit ensuite l'intégrité interne de cette copie, pas son authenticité distante.
Le module et la version d'une séance se retrouvent via son snapshot local.

`recognition` garde les résultats détaillés. `attendance.recognition_results`
conserve leur référence et les seules métadonnées nécessaires à la revue, sans
dupliquer détections complètes, candidats, scores ou biométrie. Les signalements
ne contiennent que des IDs de détection. `auth` s'appuie sur Keystone ; un étudiant
est un dossier pédagogique, jamais un compte. Les IDs des acteurs sont des
références Keystone, sans table locale d'identité. `notifications` ne reçoit aucun
accès SQL à ces données : son schéma `notifications` (issue #61,
`database/migrations/notifications/001_inbox.sql`) ne garde que des IDs, des horodatages et
les événements Kafka encodés, sans FK vers un autre schéma, et son rôle
`notifications_worker` n'a de droits que sur ce schéma.

## ERD — référentiel students

Les noms dans le diagramme sont les noms SQL sans le préfixe `students`.
Les liens représentent exclusivement des FK locales ; `||` signifie un,
`o|` zéro ou un, `o{` zéro à plusieurs, `|{` un à plusieurs.

```mermaid
erDiagram
    modules ||--o{ enrollments : inscrit
    students ||--o{ enrollments : appartient
    students ||--o{ reference_objects : reference_Swift
    modules ||--o{ roster_snapshots : versions
    roster_snapshots ||--|{ roster_rows : ordre_officiel
    students ||--o{ roster_rows : identifiant_pedagogique
    students {
        varchar student_id PK
        varchar student_name
        timestamptz created_at
    }
    modules {
        varchar module_id PK
        varchar module_name
    }
    enrollments {
        varchar module_id PK,FK
        varchar student_id PK,FK
        varchar state
    }
    reference_objects {
        varchar reference_id PK
        varchar student_id FK
        varchar container
        varchar object_id
        varchar etag
    }
    roster_snapshots {
        varchar snapshot_id PK
        varchar module_id FK
        integer roster_version
        varchar source_id
        integer row_count
    }
    roster_rows {
        varchar snapshot_id PK,FK
        varchar student_id PK,FK
        integer roster_position
        varchar student_name
    }
```

## ERD — domaine attendance

Tous ces noms appartiennent au schéma `attendance`. Le snapshot est une copie
REST, sans relation SQL avec `students`. Le FK composite de `sessions` vers son
résultat courant impose que celui-ci appartienne à la même séance.

```mermaid
erDiagram
    roster_snapshots ||--|{ roster_rows : copie_ordonnee
    roster_snapshots ||--o{ sessions : fige
    sessions ||--o{ photo_objects : objets_Swift
    sessions ||--o{ photo_upload_requests : idempotence_upload
    sessions ||--o{ recognition_results : references
    recognition_results ||--o{ proposals : propositions
    recognition_results ||--o{ review_flags : signalements
    recognition_results ||--o{ reviews : revues_versionnees
    roster_rows ||--o{ proposals : eleve_du_snapshot
    reviews ||--|{ review_decisions : decisions_individuelles
    roster_rows ||--o{ review_decisions : eleve_du_snapshot
    reviews ||--o{ review_resolutions : resolutions
    review_flags ||--o{ review_resolutions : detection_signalee
    roster_rows o|--o{ review_resolutions : identifie_ou_exclut
    reviews ||--o| finalizations : revue_choisie
    sessions ||--o| finalizations : une_finalisation
    sessions {
        varchar session_id PK
        varchar snapshot_id FK
        varchar current_result_id FK
        integer revision
    }
    recognition_results {
        varchar result_id PK
        varchar session_id FK
        varchar event_id UK
        text schema_version
        varchar outcome
        integer detection_count
    }
    proposals {
        varchar result_id PK,FK
        varchar student_id PK,FK
        char proposed_status
    }
    review_flags {
        varchar result_id PK,FK
        varchar detection_id PK
    }
    reviews {
        varchar review_id PK
        varchar session_id FK
        varchar result_id FK
        varchar snapshot_id FK
        integer session_revision
        varchar reviewer_id
        timestamptz reviewed_at
    }
    review_decisions {
        varchar review_id PK,FK
        varchar student_id PK,FK
        varchar snapshot_id FK
        char status
        varchar reason
    }
    review_resolutions {
        varchar review_id PK,FK
        varchar detection_id PK,FK
        varchar student_id FK
        varchar reason
    }
    finalizations {
        varchar finalization_id PK
        varchar session_id FK,UK
        varchar review_id FK,UK
        varchar result_id FK
        varchar finalized_by
        timestamptz finalized_at
    }
```

Le diagramme résume les colonnes ; les migrations sont la définition complète.
`roster_snapshots`, `roster_rows` et `photo_objects` ont la structure détaillée
dans la table suivante et dans le SQL.

## Tables, clés et règles

| Tables | Rôle et intégrité |
| --- | --- |
| `students.students`, `students.modules` | PK textuelles opaques ; nom obligatoire, non blanc, limité à 200 caractères ; date de création. |
| `students.enrollments` | PK `(module_id, student_id)`, FK locales étudiant/module ; état `enrolled` ou `withdrawn`, horodatage. Pas de FK du snapshot vers cette relation mutable : retirer une inscription ne réécrit pas l'histoire. |
| `students.reference_objects` | PK `reference_id`, FK étudiant, unicité `(container, object_id)` ; etag obligatoire de 32 caractères hexadécimaux. Métadonnées uniquement. |
| `students.roster_snapshots` | PK `snapshot_id`, FK module, unicité `(module_id, roster_version)` ; source, version positive, capture qui/quand, corrélation, taille 1–1000. |
| `students.roster_rows` | PK `(snapshot_id, student_id)` ; FK snapshot/étudiant ; unicité `(snapshot_id, roster_position)` ; copie du nom officiel. |
| `attendance.roster_snapshots`, `attendance.roster_rows` | Même identité/version/source et ordre ; date et acteur de copie ; FK uniquement locale entre lignes et snapshot. Identifiant étudiant externe sans FK distante. |
| `attendance.sessions` | PK `session_id`, FK snapshot, révision positive croissante, acteur/date/corrélation ; FK composite `(session_id, current_result_id)` pour le résultat courant nullable. Liaison au snapshot fixe. |
| `attendance.photo_objects` | PK `photo_id`, FK séance, référence Swift privée `(container, object_id, etag)`, unicité container/objet ; acteur/date/corrélation du stockage. Aucun contenu photo. |
| `attendance.photo_upload_requests` | Clé d'idempotence unique par sujet/séance, SHA-256 de la requête, ETag, IDs Swift/photo réservés, binding snapshot/module/roster et échéance ; états `reserved`, `stored`, `expired`. Aucun contenu photo. Une réservation active bloque la finalisation ; après expiration Swift, elle n'est plus bloquante. |
| `attendance.outbox` | Identifiant de l’événement, référence vers la réservation, horodatage et date de confirmation. L’enveloppe `photo.stored` est reconstruite à la publication ; publiée après le commit atomique de la référence, puis marquée après l'accusé producteur. Aucun octet photo. |
| `attendance.recognition_results` | PK `result_id`, FK séance, job externe, `event_id` unique si disponible, version d'enveloppe compatible `1.x.y` explicitement fournie, corrélation, réception ; résultat `completed`, `incomplete` ou `failed`, 0–1000 détections, zéro si échec. |
| `attendance.proposals` | PK `(result_id, student_id)` ; FK composites résultat/séance, séance/snapshot et snapshot/étudiant. Statut uniquement P ou NULL (« à vérifier »), jamais A implicite. |
| `attendance.review_flags` | PK `(result_id, detection_id)` ; FK résultat/séance. Les doublons de visages ont plusieurs IDs mais une seule proposition par étudiant. |
| `attendance.reviews` | PK `review_id`, FK composites résultat/séance et séance/snapshot ; unicité `(session_id, session_revision)` ; qui/quand/pourquoi/corrélation ; motif manuel si zéro visage. |
| `attendance.review_decisions` | PK `(review_id, student_id)` ; FK revue/snapshot et snapshot/étudiant ; P/A obligatoire, motif individuel obligatoire. Acteur et date viennent de la revue. |
| `attendance.review_resolutions` | PK `(review_id, detection_id)` ; FK composites vers revue, signalement et étudiant du snapshot. `student_id` NULL signifie exclusion explicite motivée ; plusieurs détections peuvent pointer vers un seul étudiant. |
| `attendance.finalizations` | PK `finalization_id` ; une ligne maximum par séance et par revue ; FK composite séance/résultat/revue ; qui/quand/pourquoi/corrélation ; version d'export fixée à 1. |

Les colonnes obligatoires portent NOT NULL ; les exceptions volontaires sont le
résultat courant, l'event ID non disponible en REST, la proposition indécise, le
motif zéro visage hors de ce cas et l'étudiant d'une exclusion. Les identifiants
suivent S01-08 : 1–64 caractères ASCII, premier alphanumérique puis lettres,
chiffres, tirets ou soulignés. Le schéma ne définit aucun seuil de confiance.

`recognition_results.schema_version` est un `text NOT NULL`, sans valeur
par défaut, avec `CHECK (schema_version ~ '^1\.[0-9]+\.[0-9]+$')`. Attendance
est consommateur de `recognition.completed` : il conserve exactement la version
reçue, notamment `1.0.0`, `1.1.0`, `1.10.0` ou `1.12345678.123456`, sans la
remplacer par `1.0.0` ni la normaliser.
Les composantes mineure et corrective contiennent uniquement des chiffres ASCII.
Le type `text` supprime le plafond local de 16 caractères pour suivre le domaine
de versions du consommateur Kafka S01-08. Une version absente, NULL, mal formée
ou d'un autre majeur est refusée. Le futur consommateur valide aussi le reste
du contrat et son profil de confidentialité avant toute écriture ; cette
contrainte SQL ne remplace pas la validation d'événement. Les producteurs
S01-08 restent stricts sur leur propre version, actuellement `1.0.0`.

Les FK utilisent le comportement restrictif par défaut, sans cascade de
suppression. Les PK et UNIQUE créent leurs index B-tree. Index supplémentaires :
inscriptions par étudiant, références Swift par étudiant, lignes officielles par
étudiant, séances par snapshot, objets de séance par séance, revues par résultat.
Les clés composites servent aussi les recherches par résultat, snapshot ou séance
en première position. Aucun gain de performance n'est revendiqué sans mesure.

## Snapshots, revue et finalisation

Un snapshot et toutes ses lignes se créent dans une seule transaction. Un trigger
différé vérifie le nombre exact de lignes au commit. Des positions positives,
distinctes et bornées par `row_count` garantissent l'ordre contigu 1..N. Les
modifications/suppressions de snapshots et lignes sont refusées. Une insertion
ultérieure ne peut ni dépasser la taille ni réutiliser une position. Changer un
nom courant ou une inscription n'altère aucun nom officiel enregistré. Une nouvelle
liste exige un nouveau snapshot/version, jamais un UPDATE du précédent.

Une revue et ses décisions/résolutions se créent également dans une transaction.
Le contrôle différé exige un résultat courant complet, la révision courante,
exactement une proposition et une décision par étudiant, toutes les résolutions
requises et, à zéro visage, un motif explicite de vérification manuelle. Chaque A
est ainsi une décision individuelle avec motif, sans valeur A par défaut.
Les signalements et propositions sont figés dès la première revue du résultat.
Les différentes revues restent conservées, avec une révision de séance distincte.

Une finalisation recontrôle immédiatement la revue, son résultat et sa révision,
ainsi que la chronologie réception → revue → finalisation. Les écritures du domaine
prennent le verrou de la séance pour sérialiser les insertions avec finalisation.
Une séance finalisée refuse les écritures ordinaires, résultats tardifs compris.
Le SQL n'implémente pas de parcours de correction après finalisation ni d'effacement
administratif ; ces parcours exigent des décisions ultérieures approuvées.

### Barrière de finalisation et snapshots concurrents

Le seul `SELECT ... FOR UPDATE` était insuffisant : une transaction REPEATABLE
READ ayant lu une séance revue avant sa finalisation pouvait ensuite verrouiller
la ligne inchangée et ne pas voir la finalisation dans son ancien snapshot.
Elle pouvait ainsi insérer puis valider un résultat tardif, contrairement à BR-12.

Après les contrôles humains et chronologiques, la première finalisation effectue
`UPDATE attendance.sessions SET revision = revision` sur la ligne déjà verrouillée.
PostgreSQL crée réellement une nouvelle version de ligne, même sans modification
de valeur. `guard_session` accepte uniquement cette absence de changement avant
finalisation ; toute modification logique conserve les contrôles existants de
liaison fixe et de révision strictement croissante. Après finalisation, même une
mise à jour sans changement reste refusée. Aucune colonne, révision métier ou
copie d'état finalisé n'est ajoutée : la revue reste valide, y compris lorsqu'elle
est créée et finalisée dans la même transaction. Les finalisations en double
restent soumises aux contraintes uniques existantes.

L'écriture parent et l'insertion de finalisation sont atomiques. Si la transaction
échoue ou est annulée, aucune barrière ni finalisation ne subsiste. Une ancienne
transaction REPEATABLE READ ne peut plus verrouiller cette version après commit :
elle échoue avec `40001`. En READ COMMITTED, le contrôle voit la finalisation et
rejette le résultat avec `23514`. Le comportement de snapshot et de verrouillage
est décrit dans la [documentation PostgreSQL 18](https://www.postgresql.org/docs/18/transaction-iso.html#XACT-REPEATABLE-READ).
Une erreur de sérialisation exige d'abandonner la transaction ; ne jamais rejouer
l'insertion seule sans relire l'état de finalisation dans une nouvelle transaction.

L'ordre de verrouillage reste celui de la séance parent ; l'UPDATE reprend un
verrou déjà détenu et n'introduit ni nouvelle table de garde ni récursion entre
triggers. Les fonctions restent exécutées avec les droits de l'appelant ; aucun
GRANT ni SECURITY DEFINER n'est ajouté. Si le traitement d'un nouveau résultat
courant détient le verrou en premier, il met à jour résultat courant et révision
dans sa transaction, comme exigé ci-dessous. Après son commit, une finalisation
en attente ne peut plus utiliser l'ancienne revue : `23514` en READ COMMITTED,
`40001` avec un ancien snapshot REPEATABLE READ.

Huit tests réels utilisent des connexions indépendantes et vérifient les deux
ordres, les deux isolations, l'unicité, la révision de revue et l'annulation. Les
attentes sont coordonnées par `pg_blocking_pids`, avec délais bornés. Ces tests
ne constituent ni un essai de charge ni une preuve de tous les ordonnancements
ou de l'absence générale de deadlocks entre transactions multi-séances.

### Signalements et création de revue

Sous REPEATABLE READ, le verrou seul laissait deux transactions valider des
écritures incompatibles. Une revue pouvait ignorer un signalement ajouté après
sa lecture et finaliser avec une résolution manquante. Dans l'ordre inverse,
l'insertion d'un signalement pouvait ignorer une revue déjà validée.

Après les contrôles d'immutabilité, `guard_evidence` exécute également
`UPDATE attendance.sessions SET revision = revision` pour les insertions dans
`review_flags` et `reviews`. L'UPDATE reprend le verrou de la même séance et
crée une version physique sans changer la révision métier de la séance ni celle
de la revue. Il est validé ou annulé avec l'insertion. Le contrôle différé de
complétude de la revue et son contrôle immédiat lors de la finalisation restent
applicables.

Sous REPEATABLE READ, si la transaction concurrente a validé sa nouvelle
version de la séance après la prise du snapshot, PostgreSQL rejette l'opération
avec `40001`. Sous READ COMMITTED, un signalement manquant dans les résolutions
ou un ajout à un résultat déjà revu entraîne `23514`. Une séance finalisée
possède une résolution pour chaque signalement du résultat retenu, dans la revue
humaine référencée par la finalisation.

Trois vues évitent de dupliquer les statuts :

- `session_states` distingue `draft`, `review_required`, `reviewed`, `finalized`.
- `final_decisions` expose exclusivement les décisions de la revue finalisée,
  avec les noms/positions officiels. Tout export doit demander explicitement
  `ORDER BY roster_position` : une table ou vue SQL n'a pas d'ordre implicite.
- `decision_audit` expose acteur/date/corrélation, séance/snapshot/résultat/revue,
  proposition initiale, décision précédente via LAG et décision après revue,
  motif. Les résolutions et finalisations conservent leurs propres motifs et
  acteurs. L'absence de décision précédente apparaît comme NULL, jamais A.

Cette trace immuable documente les décisions ; elle ne prétend pas implémenter
l'audit de toute modification sensible future. Le runner de migrations avec
historique/checksums, le rollback et l'audit général restent S02-06.

## Obligations des futurs services

Le SQL ne prouve ni l'autorisation Keystone, ni la présence réelle d'un humain,
ni la provenance authentique d'un ID. Le futur service doit dériver l'acteur et
l'heure côté serveur, contrôler le périmètre du module, importer la liste autorisée,
vérifier les références de résultats et leur snapshot/version, identifier tous les
signalements auprès de recognition et contrôler les données d'entrée.
Il doit enregistrer atomiquement le résultat courant, la révision et leurs effets ;
un nouveau résultat invalide l'ancienne revue. Il fournit `expected_revision`,
gère les conflits et sérialise les transitions dans ses transactions.

Les contraintes uniques rejettent les doublons. Elles n'implémentent pas le rejeu
idempotent de S01-08 : canonisation, détection de contenu divergent, reçus,
outbox et absence de nouvel audit lors d'un rejeu relèvent des futurs services.
S01-09 ne stocke aucun événement Kafka ni contenu arbitraire JSON. S03-01 ajoute
une outbox normalisée : identité/version de l'événement et référence vers la
finalisation immuable. L'enveloppe est reconstruite depuis ces preuves typées ;
la règle interdisant les colonnes JSON génériques reste inchangée.

Seules des références Swift sans URL signée sont permises dans les tables
d'objets. Pas de BYTEA, large object OID, tableau de flottants, vecteur, JSON
générique, photo ou embedding. Les champs texte bornés ne permettent pas de
certifier la nature réelle d'une chaîne : validation et minimisation des entrées
restent nécessaires. Chiffrement, rétention, consentement et suppression des
copies/backups ne sont pas démontrés par le DDL.

## Compatibilité examinée en lecture seule

| Source locale et commit | Alignement S01-09 |
| --- | --- |
| `docs/S01-02-attendance-spec`, `ba453557735090dacc1d5bf58ad0a61cd39af5d6` | BR-01 à BR-12 : proposition P/NULL, décisions P/A humaines, résolutions motivées, snapshot fixe, revue liée au résultat et absence de modification silencieuse après finalisation. Les six IDs, noms, ordre et P/A synthétiques suivent l'exemple. |
| `feat/S01-08-api-kafka-contracts`, `c625075429c2c25955512ebb3905ff7439a3458b` (PR #86) | IDs textuels, snapshot/version/source, quatre états de séance dérivés, révision, result/review/finalization IDs, Swift container/object/etag, corrélation. Consommateurs compatibles `1.x.y` sans plafond de 16 caractères ; version exacte préservée en `text`. Les métadonnées de revue sont internes, pas des champs fournis par le client. |

La référence S01-02 conserve l'analyse initiale. La compatibilité Kafka a été
examinée contre S01-08 / [PR #86](https://github.com/nine11-tech/CIRRUS/pull/86)
au commit `8158da8` le 22 novembre 2026, puis au commit `c625075` le
24 novembre 2026. `git ls-remote` a confirmé ce dernier SHA ; `git show` a permis
de lire le README, la politique consommateur, le validateur et ses tests.
Le [rapport de validation](../sprints/S01-09-schema-validation.md) distingue les
vérifications exécutées des limites d'intégration. Aucun contrat S01-08 n'est
modifié ; aucune exécution de ses services n'est revendiquée.

La correction de concurrence prépare aussi la fusion non commitée de S01-02
présente dans `dev` à `2f65efc498c8ad94cec05f1154488b52e57779d2`. Les règles
importées, leur adaptateur synthétique et leurs critères ne sont pas réécrits.

## Décisions nécessitant approbation

| Décision / limite | Approbation attendue |
| --- | --- |
| S01-02 V1 : revue individuelle de tous les P/A, exclusion des inconnus, zéro visage et correction après finalisation | R1 et R4 avec R3 |
| Moment de création de la copie de snapshot, correction administrative et photos multiples par séance | R1/R4 avec R3 ; aucune politique de regroupement inventée ici |
| Classification des détections et exhaustivité des signalements, accès aux résultats protégés | R4 avec R3 ; aucun seuil numérique fixé |
| Conservation, effacement des snapshots/revues/objets et sauvegardes, accès autorisés et données réelles | R4/R1 avec R3 ; aucun délai inventé, données réelles toujours bloquées |
| Version PostgreSQL et image exacte, vérification CPU, rôles de déploiement, rétention idempotence/outbox | Propositions R5 ci-dessous ; confirmation R3/R4/R5 et exécution sur les CPU cibles encore nécessaires |
| Fusion/approbation de S01-02 et S01-08 et gel des contrats d'intégration | R1/R4/R5 ; ces documents ne valent pas leur approbation |

### Propositions de provisionnement R5, sans implémentation

La revue R5 de [la PR #88](https://github.com/nine11-tech/CIRRUS/pull/88)
propose les choix suivants. Ils restent à confirmer ; ce correctif ne crée
aucune infrastructure ni aucun rôle.

| Sujet | Proposition R5 et limite |
| --- | --- |
| Version candidate | PostgreSQL **18.7**, image `postgres:18.7-trixie@sha256:eb63372c1e05c755f55fa30cbd07aecc443676fc6c0fa90b9002d01537841e1a`, statut `candidate` dans `infrastructure/versions.toml` de S01-06 / [PR #91](https://github.com/nine11-tech/CIRRUS/pull/91), vérifié par `git show` au commit `932e0bfe9ae85d093582b5ea634a4fd8cd2b8119` le 24 novembre 2026. Les essais locaux de ce correctif sont distincts de cette image ; aucune nouvelle preuve CPU ou image n'est revendiquée. |
| Isolation | Une instance PostgreSQL avec une base par service ; aucun accès SQL entre services. Keystone conserve l'identité et l'autorisation, sans magasin d'identités concurrent pour auth. |
| Rôles | Par service, `<svc>_migrator` possède le schéma et applique les migrations ; `<svc>_app` reçoit USAGE et les seuls droits applicatifs nécessaires, sans DDL ni contournement des contraintes. |
| Credentials | Kubernetes Secrets au déploiement ou configuration d'environnement locale ; jamais de valeurs secrètes commitées. |
| Fiabilité | L'outbox `photo.stored` et ses réservations idempotentes ont été ajoutées par S02-19. Les outboxes génériques et `consumed_events` restent différés à une migration ultérieure (S03-05). La rétention des données de suivi reste à convenir avec les contrats Kafka et la confidentialité. |
| Travaux ultérieurs | Provisionnement local S01-14, provisionnement Kubernetes S03-19/S03-23 et jobs de migration avec rôle migrateur/runner S02-06 restent des tâches séparées. |

Instructions de migration et tests : [runbook PostgreSQL](../operations/postgresql.md).
