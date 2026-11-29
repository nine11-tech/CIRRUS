# ADR 0005 — Historique de migrations et attribution d'audit S02-06

Statut : implémentation locale S02-06 ; intégration Auth/Students à vérifier.

Les schémas initiaux S01-09 restent inchangés. Le runner applique les migrations
dans un ordre explicite, conserve leur empreinte SHA-256 et refuse une base
préexistante sans historique. L'adoption d'un schéma S01-09 exige une comparaison
avec une référence issue des fichiers approuvés ; elle n'est jamais implicite.
Le rollback ne concerne que la migration d'audit vide, dans une base isolée.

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

Cette frontière suppose que le service Auth/Students relaie le résultat Keystone
vérifié, pas une valeur fournie par le client. Ces services n'étant pas encore
implémentés dans `dev`, les tests prouvent la restriction SQL et l'attribution
du sujet injecté par un rôle de service synthétique, pas une validation Keystone
de bout en bout. Le provisionnement réel des rôles, l'authentification PostgreSQL
et la purge des contextes privés persistés restent à définir avant déploiement.
Voir le [runbook](../operations/postgresql.md) pour les commandes et limites.
