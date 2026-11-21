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
| BR-04 | Les doublons de détection sont signalés et revus ; un étudiant ne possède qu'une ligne de présence. |
| BR-05 | Identités ambiguës et faible confiance exigent une revue ; aucun seuil numérique n'est inventé dans S01-02. |
| BR-06 | Un traitement échoué ou incomplet ne finalise rien. Pour cet exemple V1, la finalisation attend un résultat complet. Zéro visage exige une vérification manuelle explicite de la séance et une décision pour chaque étudiant. |
| BR-07 | L'export final contient tous les étudiants du snapshot officiel exactement une fois, avec leurs noms officiels et dans l'ordre original. Aucune personne hors liste n'est ajoutée silencieusement. |
| BR-08 | Seules les personnes autorisées sur le module peuvent revoir, modifier ou finaliser. Le test injecte une autorisation locale ; Keystone reste propriétaire de l'identité et des droits réels. |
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
