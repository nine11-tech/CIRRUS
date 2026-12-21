# S01-02 — Règles métier et acceptation P/A, V1

Statut : décisions proposées par R3 et accordées par R3 pour la spécification
initiale ; validation de R1 et R4 en attente. Ce document ne constitue pas leur
approbation. Responsable : R3 ; soutiens : R1 et R4 ; priorité P0 ; 3 points ;
dépendance inchangée : S01-01, dont la clôture reste à vérifier avec R1.

Sources : [brief officiel](../source/requirements.txt),
[roadmap canonique](../../roadmap.html), [architecture](../architecture/overview.md)
et [confidentialité](../security/privacy.md).

## Portée et vocabulaire

S01-02 décrit les décisions de présence et des exemples exécutables locaux.
L'adaptateur en mémoire vit uniquement dans les tests. Les fixtures JSON sont des
exemples de test, pas des contrats REST ou Kafka. Aucun service, schéma PostgreSQL,
modèle de reconnaissance, stockage ou fournisseur d'identité n'est implémenté.
S01-08 et S01-09 restent hors périmètre.

- **Connu** : un visage avec une seule identité proposée, jugée fiable par
  l'adaptateur de reconnaissance et présente sur la liste officielle.
- **Inconnu** : visage sans identité fiable ; aucune identité attribuée par défaut.
- **Doublon** : plusieurs détections désignent le même étudiant. À distinguer du
  rejeu du même événement, qui ne doit avoir aucun nouvel effet métier.
- **Ambigu** : plusieurs identités possibles, faible confiance ou autre doute.
- **Manquant** : étudiant de la liste sans reconnaissance fiable. Une non-détection
  ne prouve pas l'absence : hors cadre, visage masqué ou erreur sont possibles.
- **Brouillon** : propositions à vérifier ; une valeur vide signifie « à vérifier »,
  jamais « absent ». Seul l'export final utilise exclusivement P et A.

Les identifiants, noms, détections et personnes effectuant la revue sont fictifs.
Aucune photo, donnée biométrique, clé secrète ou information d'étudiant réel.

## Règles V1 proposées

| ID | Règle |
| --- | --- |
| BR-01 | Une reconnaissance fiable peut proposer P ; aucune proposition ne finalise la séance. |
| BR-02 | Toute absence A exige une décision humaine explicite pour cet étudiant, avec motif. Aucune absence par défaut, délai ou complément de la liste reconnue. |
| BR-03 | Chaque visage inconnu doit être signalé et résolu par une personne autorisée : attribution vérifiée à un étudiant de la liste ou exclusion explicite motivée. |
| BR-04 | Plusieurs détections d'un même étudiant sont signalées et revues ; un étudiant ne possède qu'une ligne de présence. Chaque détection possède un ID distinct dans son résultat : un ID de détection répété rend ce résultat invalide, sans déduplication silencieuse. |
| BR-05 | Identités ambiguës et faible confiance exigent une revue ; aucun seuil numérique n'est inventé dans S01-02. |
| BR-06 | Un traitement échoué ou incomplet ne finalise rien. Pour cet exemple V1, la finalisation attend un résultat complet. Zéro visage exige une vérification manuelle explicite de la séance et une décision pour chaque étudiant. |
| BR-07 | L'export final contient tous les étudiants du snapshot officiel exactement une fois, avec leurs noms officiels et dans l'ordre original. Aucune personne hors liste n'est ajoutée silencieusement. |
| BR-08 | Seules les personnes autorisées sur le module peuvent revoir, modifier ou finaliser. L'export CSV exige aussi un acteur authentifié avec la permission d'export pour le module de la séance, déterminé depuis son snapshot officiel de confiance et jamais depuis un identifiant de module fourni par l'appelant. Ce contrôle précède toute restitution du CSV. Le test injecte une autorisation locale ; Keystone reste propriétaire de l'identité et des droits réels. |
| BR-09 | Revue, résolutions d'identité, corrections, absences et finalisation sont traçables : qui, quand, quoi, avant, après et pourquoi. |
| BR-10 | Le rejeu identique d'un événement ne crée ni présence ni audit supplémentaire. Même identifiant avec contenu différent : rejet. Aucun mécanisme Kafka n'est implémenté ici. |
| BR-11 | Chaque séance référence un snapshot identifié et versionné. Une revue porte sur ce snapshot, cette séance et un résultat précis ; un nouveau résultat rend l'ancienne revue inutilisable. |
| BR-12 | Une séance finalisée ne change pas silencieusement. Les résultats tardifs et modifications ordinaires sont refusés. Une correction ultérieure exige un parcours distinct, explicitement autorisé et audité, encore à définir. |

Pour rendre l'exemple initial déterministe, la finalisation exige une décision P/A
pour chaque étudiant, y compris les P proposés, et la résolution de tous les
signalements. Une décision par étudiant peut être recueillie dans une revue de
séance ; les A doivent rester des confirmations individuelles explicites.
Une résolution d'identité ne suffit pas, à elle seule, à finaliser une présence.
Une correction manuelle peut établir P même sans visage détecté ou infirmer une
proposition P ; son motif est obligatoire.

### Validité des résultats de reconnaissance

Ces domaines sont ceux déjà utilisés par les fixtures et l'adaptateur V1 :

| Champ requis | Valeurs permises, de type chaîne |
| --- | --- |
| `outcome` du résultat | `completed`, `incomplete`, `failed` |
| `assessment` de chaque détection | `reliable`, `unknown`, `ambiguous`, `low_confidence` |

Une valeur absente, vide, mal orthographiée ou d'un autre type est refusée par
`AcceptanceError`, sans valeur par défaut. `known`, `duplicate`, `missing` et
`failed` ne sont pas de nouvelles catégories d'assessment : connu correspond à
une proposition fiable, doublon d'identité et étudiant manquant sont des constats
du rapprochement, et échec/incomplet sont des états du résultat. Les états
`failed` et `incomplete` restent valides à la réception et bloquent la finalisation.

`detections` doit être une liste, éventuellement vide, de détections structurées.
Chaque `detection_id` est une chaîne non vide, unique dans ce résultat, et chaque
`candidates` une liste d'identifiants non vides. Une liste absente ou mal typée
n'est jamais interprétée comme « zéro visage ». Un ID de détection dupliqué,
même avec un contenu identique, est rejeté avant tout dictionnaire de rapprochement
ou de résolution : ni écrasement ni déduplication. Réutiliser un ID de détection
dans un autre résultat identifié reste possible ; la revue est liée au résultat
exact par BR-11. Cela ne modifie pas BR-10 sur le rejeu d'un événement identique.

Un résultat invalide ne remplace pas le résultat valide courant, ne crée pas de
reçu d'événement, de présence finale ou d'audit partiel. Une revue visant cet
événement rejeté ne peut pas finaliser. Un résultat valide précédent reste
utilisable avec sa propre revue ; il n'est pas invalidé par une entrée refusée.
Ces contrôles locaux ne remplacent pas la validation complète des contrats S01-08.

Les cinq frontières restent celles de l'architecture : auth/Keystone pour les
droits, students pour la liste officielle et ses snapshots, recognition pour les
résultats, attendance pour la revue et la finalisation, notifications pour les
notifications approuvées. Pas d'écriture directe dans les bases des autres services.
La roadmap prévoit `attendance.generated` une fois par séance finalisée ; les
enveloppes, l'outbox et les garanties de livraison relèvent des tâches suivantes.

## Exemple synthétique et CSV

Le snapshot `synthetic-roster`, version 1, appartient à `synthetic-module`.
La séance `synthetic-session` utilise le résultat `synthetic-result-1`.
L'ordre volontairement non alphabétique permet de détecter un tri accidentel.

| Ordre | Étudiant fictif | Résultat / revue humaine | Final |
| --- | --- | --- | --- |
| 1 | SYN-003 / Gamma | Non détecté ; présence confirmée par appel fictif | P |
| 2 | SYN-001 / Alpha | Reconnu deux fois ; doublon résolu et présence confirmée | P |
| 3 | SYN-006 / Zeta | Non détecté ; absence confirmée explicitement par appel fictif | A |
| 4 | SYN-002 / Beta | Visage inconnu identifié manuellement | P |
| 5 | SYN-005 / Epsilon | Ambiguïté Delta/Epsilon résolue en faveur d'Epsilon | P |
| 6 | SYN-004 / Delta | Candidat écarté ; absence vérifiée indépendamment de la reconnaissance | A |

Format V1 : UTF-8 sans BOM, virgule, en-tête exact
`student_id,student_name,status`, lignes LF et retour final ; échappement CSV
standard pour les noms contenant virgules ou guillemets. Les noms viennent du
snapshot. Les statuts sont exactement P ou A. Un export final non revu est refusé.
Ce choix suit la demande R3 ; aucun contrat existant n'impose un autre format.

### Autorisation de lecture et d'export CSV

Un CSV final contient des données pédagogiques : sa finalisation n'en fait pas
une ressource publique. À chaque export, vérifier d'abord l'authentification et la
permission sur le module de la séance. Le module cible provient de la séance et
de son snapshot officiel chargé depuis une source de confiance ; un module, rôle
ou identifiant d'acteur transmis par l'appelant ne constitue pas une autorisation.
Un acteur autorisé pour le module A n'obtient aucun CSV du module B sans droit
pour B. L'absence d'authentification, une permission insuffisante ou révoquée et
l'absence du composant de contrôle d'accès entraînent un refus sans contenu CSV.
Même autorisé, un acteur ne peut exporter une séance non revue/non finalisée.
Le format, le contenu et l'ordre officiel décrits ci-dessus restent inchangés.

Dans les tests seulement, `SyntheticExportAuthorizer.issue()` est appelé par le
harnais de confiance pour créer un contexte authentifié fictif : handle opaque
en mémoire, sujet fictif et permissions copiées par module. `attendance.export`
est une permission de test, pas une nouvelle matrice de rôles de production.
`AttendanceAdapter` capture le module de la copie du snapshot à sa construction ;
`export_csv(credential=...)` n'accepte aucun paramètre `module_id`, `role` ou
`actor_id`. Chaque lecture consulte l'autorisation injectée avant de tester l'état
ou construire le CSV. Un dictionnaire prétendant être administrateur, un ID de
personne, un booléen ou un handle inconnu ne remplace pas cette vérification.

Cette autorité en mémoire n'authentifie personne réellement et ne doit pas être
exposée à des requêtes client. Son injection, ses émissions/révocations et le
booléen `authorized` de la finalisation restent des mécanismes du harnais de test.
La production doit valider l'identité via Keystone, dériver les droits côté serveur
et charger la séance/snapshot de confiance. Aucun endpoint, fournisseur d'identité,
compte réel, jeton réel ou service d'autorisation n'est implémenté ici.

## Acceptation et reproduction locale

- [Scénarios Given/When/Then](../../tests/acceptance/S01-02-attendance.feature).
- [Snapshot fictif](../../tests/fixtures/attendance/official-roster.json),
  [résultats fictifs](../../tests/fixtures/attendance/recognition-cases.json),
  [revue fictive](../../tests/fixtures/attendance/review-decisions.json),
  [CSV attendu](../../tests/fixtures/attendance/expected-reviewed.csv).
- [Tests exécutables](../../tests/test_attendance_acceptance.py) et
  [adaptateur local](../../tests/attendance_adapter.py), bibliothèque standard Python.

Depuis la racine, dans l'environnement Linux documenté par le dépôt :

```sh
python3 -B -m unittest discover -s tests -p test_attendance_acceptance.py -v
make validate
make test
```

Les tests sont découverts par `make test` sans dépendance supplémentaire. Le fichier
`.feature` est la spécification lisible ; il n'est pas exécuté par un moteur
Gherkin. Chaque scénario indique le test unittest correspondant. La comparaison
avec le CSV attendu est exacte, et ses contre-exemples changent un statut, l'ordre,
suppriment une ligne ou la dupliquent. Les refus vérifient l'absence de finalisation
et d'audit partiel. Aucun succès d'intégration ou de déploiement n'est revendiqué.

Les 16 scénarios initiaux restent présents avec leur sens d'origine. Les cas
supplémentaires couvrent les accès CSV par module et la validation négative des
résultats. Les 23 méthodes d'acceptation initiales sont conservées, avec un contexte
d'export explicite pour ne pas contourner le nouveau contrôle. Les entrées invalides
sont construites en mémoire ; les fixtures et le CSV de référence ne changent pas.

## Compatibilité examinée en lecture seule

- S01-08 / PR #86 : commit `8158da82f2103d9f86f757d535de8b94a89f486a`.
  L'OpenAPI d'export exige une identité Keystone, un rôle autorisé et le périmètre
  du module ; le module provient de la ressource, pas d'un paramètre client.
  Les domaines `outcome` et `assessment` ci-dessus correspondent exactement à
  ceux de son résultat de reconnaissance. Le format CSV et les règles de revue
  sont conservés. Le champ local `recognition_event_id` désigne le résultat de
  l'exemple S01-02 ; les fixtures ne deviennent pas des enveloppes Kafka.
- `origin/dev` récupéré : `06128fe7e90ad2a65d8504ed768abd58f5ffe298`, comparé à
  l'ancêtre commun `940a7ac03cdb316354e6f36dd55bc671b1226694`. Ses changements
  concernent S01-07 : guide des sprints, rapport, auditeur et tests de l'auditeur.
  Aucun chemin modifié ne recoupe ceux de S01-02. Cela n'est pas une preuve de
  réussite du futur résultat fusionné : relancer la CI sur le dernier `dev`
  avant intégration, puis sur la révision intégrée. Aucun merge/rebase/cherry-pick
  n'est effectué dans ce travail.
- S01-01 reste la dépendance canonique. La tête récupérée de PR #84,
  `20bcdfacb3d7bc33469f4296538c492a7b5d51ea`, n'est pas ancêtre de ce `origin/dev`,
  qui ne contient pas encore son document S01-01. Son intégration et la clôture
  de la dépendance restent à confirmer avec R1 ; aucune approbation ou clôture
  GitHub n'est déduite de ce contrôle Git.

## Décisions d'équipe encore ouvertes

| Sujet | À valider avec | Position de cet exemple / question restante |
| --- | --- | --- |
| Approbation de cette V1 et expérience de revue | R1, R4, avec R3 | Validation individuelle des A, validation des P et résolution de tous les signalements avant finalisation ; accord R1/R4 non reçu. |
| Fiabilité et seuils | R4, avec R3 | Les catégories sont injectées. Modèle, seuil, faux positifs et faux négatifs doivent être évalués ; aucune mesure d'IA ici. |
| Preuves de présence/absence et exclusion d'inconnus | R1, R4, avec R3 | Appel non biométrique fictif pour l'exemple ; procédure réelle et traitement des visiteurs à confirmer. |
| Panne, photos multiples et résultats tardifs | R1, R4, avec R3 | Échec/incomplet bloquent cet adaptateur ; zéro visage requiert une revue explicite. Décider d'un éventuel parcours entièrement manuel et des règles de regroupement des photos. |
| Correction après finalisation | R1, R4, avec R3 | Refus des modifications ordinaires ; définir autorité, nouvelle version d'export, conservation de l'historique et notification éventuelle. |
| Snapshot et mise à jour administrative | R1, avec R3 | Référence versionnée fixée pour l'exemple ; choisir quand la figer et comment traiter une correction de liste. |
| Droits détaillés | R1, R4, avec R3 | Accès limité au module déjà requis ; matrice de rôles et délégation à préciser sans remplacer Keystone. |
| CSV et conservation | R1, R4, avec R3 | Format ci-dessus proposé par R3 ; valider les besoins administratifs et durées de conservation. Les données réelles restent bloquées par les exigences de confidentialité. |
| Dépendance S01-01 et revue de PR | R1 | Confirmer la dépendance et obtenir la revue exigée par CONTRIBUTING avant clôture. |

Les critères locaux de S01-02 sont vérifiables par cette spécification et son
adaptateur. Leur réussite ne vaut ni approbation R1/R4, ni clôture de S01-01, ni
validation d'un futur service réel.
