# ADR 0003 — Snapshots et décisions PostgreSQL, S01-09

Statut : proposition R3 pour S01-09 ; confirmations R1/R4/R5 requises selon
le [registre des décisions](../architecture/postgresql-schema.md#décisions-nécessitant-approbation).

Le brief impose listes officielles, données structurées, références Swift et
présences. L'architecture attribue les listes à students et la finalisation à
attendance. S01-02 exige une revue liée à un snapshot et un résultat précis ;
S01-08 propose des IDs textuels, révisions et références Swift structurées.

Décision proposée : migrations SQL transactionnelles numérotées par propriétaire,
sans dépendance entre bases. Attendance persiste une copie autorisée immuable du
snapshot lu par REST. Les PK/FK restent locales. Unicité étudiant/snapshot et
position/snapshot, taille exacte et noms copiés préservent l'ordre officiel.

Les propositions restent P ou indécises ; les décisions humaines P/A sont dans
des revues immuables, distinctes de la finalisation unique. Une vue expose les
décisions de la revue choisie, évitant une seconde copie mutable des P/A. Les
acteurs, motifs, dates et corrélations conservent la trace ; les triggers protègent
les invariants locaux, sans prétendre autoriser l'utilisateur à la place de Keystone.

Conséquences : petite duplication du roster entre propriétaires, à vérifier par
le futur adaptateur REST. Les noms et décisions historiques ne changent pas
silencieusement. Les corrections après finalisation et l'effacement nécessiteront
un parcours explicitement approuvé, avec politique de conservation et migration
adaptée. Le provisionnement des rôles, le runner avec historique/rollback S02-06,
les reçus/outbox et la production restent hors de S01-09.

Les ERD, contraintes, hypothèses et approbations attendues sont détaillés dans
le [schéma](../architecture/postgresql-schema.md) ; les commandes et limites de
validation sont dans le [runbook](../operations/postgresql.md).
