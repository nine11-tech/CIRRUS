# ADR 0005 — Historique de migrations et attribution d'audit S02-06

Statut : implémentation locale S02-06 ; intégration Auth/Students à vérifier.

Les schémas initiaux S01-09 restent inchangés. Le runner applique les migrations
dans un ordre explicite, conserve leur empreinte SHA-256 et refuse une base
préexistante sans historique. L'adoption d'un schéma S01-09 exige une comparaison
avec une référence issue des fichiers approuvés ; elle n'est jamais implicite.
Le rollback ne concerne que les migrations d'audit sans ligne historique, dans
une base isolée. La migration `002` publiée et suivie par empreinte reste
inchangée ; `003` est une migration additive pour les bases ayant déjà appliqué
`002`.

Le service Students reste propriétaire de ses tables et de son audit. Une
modification sensible porte le sujet applicatif, le rôle PostgreSQL, la ressource,
l'action, l'heure serveur, la corrélation et, pour l'inscription, les seuls états
avant/après. Le service doit vérifier le sujet et l'autorisation auprès de
Keystone avant d'appeler `students.bind_verified_actor` dans la transaction de
mutation. Cette fonction est interdite à `PUBLIC` ; le rôle de service désigné
reçoit seulement `EXECUTE` et les droits métier nécessaires. Le contexte privé
est lié au backend et à la transaction. Un paramètre de session libre ne peut
donc pas attribuer un autre acteur. Le trigger échoue fermé si le contexte ou
l'écriture d'audit manque. Aucun jeton ou payload étudiant n'est journalisé.

Pour une inscription, l'identité complète est `(module_id, resource_id)` :
`resource_id` désigne toujours l'étudiant et `module_id` le module. Cette colonne
est nullable pour les autres actions et pour les lignes historiques créées par
`002` avant la correction ; celles-ci ne peuvent pas être réattribuées à un module
sans preuve indépendante. Aucune FK avec suppression en cascade n'est ajoutée.
`003` ajoute aussi des triggers `BEFORE TRUNCATE` sur les quatre tables métier
auditées et sur `sensitive_audit`. Ils refusent toute troncature, même via
`CASCADE`, avant destruction de données. Le propriétaire de la base ou un
superutilisateur pouvant modifier les triggers reste hors de cette protection ;
les rôles applicatifs ne doivent détenir ni propriété ni DDL.

Cette frontière suppose que le service Auth/Students relaie le résultat Keystone
vérifié, pas une valeur fournie par le client. Ces services n'étant pas encore
implémentés dans `dev`, les tests prouvent la restriction SQL et l'attribution
du sujet injecté par un rôle de service synthétique, pas une validation Keystone
de bout en bout. Le provisionnement réel des rôles, l'authentification PostgreSQL
et la purge des contextes privés persistés restent à définir avant déploiement.
Le contexte garde le sujet vérifié, la corrélation, le rôle et l'instant de liaison
pour chaque transaction ayant appelé `bind_verified_actor`. Il sert à prouver
l'attribution dans les triggers avec la paire PID/transaction ; il n'est pas une
copie de l'historique métier. Actuellement il n'expire jamais. R4 (confidentialité)
et R3 (base) doivent définir une durée bornée, une justification d'accès et un
propriétaire opérationnel avant un job de purge. Celui-ci devra éviter toute
transaction encore active, par exemple en ne sélectionnant que des transactions
terminées attestées et plus anciennes qu'une marge de sécurité approuvée ; un
simple seuil sur `bound_at` peut supprimer un contexte encore requis par une
longue transaction. Ne pas implémenter de DELETE automatique avant validation de
cette politique, de ses tests de concurrence et de son effet sur les sauvegardes.
Voir le [runbook](../operations/postgresql.md) pour les commandes et limites.
