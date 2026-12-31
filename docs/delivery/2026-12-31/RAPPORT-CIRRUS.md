# CIRRUS

**Architecture des services cloud · Groupe 5 · 31 décembre 2026**

## Une feuille de présence vérifiée par l’enseignant

CIRRUS aide un enseignant à préparer la feuille de présence à partir d’une photo de la classe. L’enseignant choisit un module et une séance, envoie la photo, vérifie les résultats, puis exporte une décision par étudiant : **P** (présent) ou **A** (absent). La liste officielle reste la référence. Un visage manquant ou détecté deux fois ne décide de rien : c’est toujours l’enseignant qui tranche.

**État au 31 décembre 2026 : démonstration locale avec des données synthétiques.** La démonstration tourne dans le navigateur, avec des étudiants fictifs et des réponses scriptées. Elle produit six lignes dans l’ordre officiel : quatre présents et deux absents. Trois limites sont à connaître dès maintenant :

- **La reconnaissance n’identifie pas encore les étudiants.** Le service trouve des visages, mais il les déclare tous « inconnus ». Les noms visibles dans la démonstration sont scriptés.
- **Le déploiement de l’application sur DevStack n’est pas prouvé.**
- **PostgreSQL n’a pas de TLS dans la version actuelle.** Kafka est configuré avec TLS.

[Capture export : Export final de la démonstration synthétique]

### L’équipe

| Membre | Responsabilité |
|---|---|
| R1 · Abderrahman Chaoui | Produit, interface de l’enseignant, coordination et recette |
| R2 · Khalid | DevStack, OpenStack, Terraform et preuves d’infrastructure |
| R3 · Hamza | Backend, PostgreSQL et registre des présences |
| R4 · Anass | Reconnaissance, évaluation et protection des données biométriques |
| R5 · Ismail | Plateforme, Kafka, automatisation et contrôles qualité |

<strong style="color:#c00000">À COMPLÉTER</strong> : noms complets des cinq membres, selon la fiche d’inscription du groupe.

Détails : [lots de travail](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/sprints/S01-01-scope-and-work-packages.md), [inscription du groupe 5](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/sprints/S01-15-registration-and-calendar.md).

---

## 1. Le parcours, de la photo au CSV

### Le parcours prévu

1. L’enseignant se connecte et ouvre une séance autorisée. Le service Attendance attache à cette séance une copie figée de la liste officielle.
2. Il envoie la photo. Attendance la dépose dans un conteneur privé Swift et enregistre seulement sa référence dans PostgreSQL.
3. L’événement Kafka `photo.stored` prévient le service Recognition. Il contient la référence de la photo, jamais l’image.
4. Recognition lit la photo dans Swift, exécute le modèle, enregistre le résultat et publie `recognition.completed`.
5. Attendance lit ce résultat par REST et le rapproche de la séance.
6. L’enseignant traite chaque signalement, puis confirme une décision P ou A pour chaque étudiant.
7. La finalisation autorise l’export CSV et produit l’événement `attendance.generated` pour Notifications.

![Flux cible des cinq services](figures/flux-fr.svg)

*Schéma de conception. Il montre la cible, pas un déploiement observé. La lecture du résultat par REST et l’événement `recognition.completed` ne sont pas dessinés.*

### Où s’arrête la réalisation

- **Pas d’identification.** Le [service de reconnaissance](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/services/recognition/runtime.py) utilise les modèles [YuNet et SFace](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/services/recognition/experiments/models.lock.json), pris sur Hugging Face. Leur taille et leur empreinte sont vérifiées au démarrage. Mais le service n’a pas de comparaison avec les étudiants inscrits : il enregistre des visages inconnus.
- **Pas de lecture par événement dans Attendance.** Attendance ne consomme pas encore `recognition.completed` ([ticket 188](https://github.com/nine11-tech/CIRRUS/issues/188)). Il lit le résultat par REST.
- **Ce que prouve le CSV.** Un CSV correct prouve que la revue et l’export fonctionnent. Il ne prouve rien sur la reconnaissance.

### Les cinq services

| Service | Rôle |
|---|---|
| Auth | Vérifie l’identité et les droits auprès de Keystone. Il n’y a pas de second annuaire. |
| Students | Fournit les étudiants, les modules et la liste officielle. |
| Attendance | Gère la séance, la photo, la revue humaine, la finalisation et l’export. |
| Recognition | Lit la photo autorisée, l’analyse et expose le résultat par une API protégée. |
| Notifications | Traite l’événement final et évite les envois en double. |

Chaque service écrit uniquement dans ses propres données. Les échanges passent par des [contrats REST](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/contracts/http/v1) et par un [catalogue d’événements Kafka](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/infrastructure/kafka/topics.json).

## 2. Les choix cloud et leur justification

La répartition vient de la [décision d’architecture 0005](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/decisions/0005-single-host-service-model.md) et du [plan de la machine](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/infrastructure/architecture/single-host-plan.json). Ce plan est accepté, mais il n’est pas encore déployé.

### IaaS : l’infrastructure OpenStack

| Composant | Pourquoi ce choix |
|---|---|
| Keystone | Une seule source pour les utilisateurs, les rôles et les projets. Nous évitons un second système d’identité. |
| Nova | Trois machines virtuelles séparent le contrôle, les services généraux et la reconnaissance. |
| Neutron | Réseaux privés et groupes de sécurité pour limiter les accès. |
| Glance | Image Ubuntu commune et contrôlée pour les machines. |
| Swift | Stockage des photos, volumineuses, hors de la base de données, avec accès privé et expiration. |
| Heat | Description de l’ensemble des machines virtuelles dans un seul modèle. |

Terraform n’est pas un service pour l’utilisateur : c’est l’outil qui décrit et crée cette infrastructure. Chaque ressource a un seul responsable : Terraform gère les réseaux, les groupes de sécurité, les conteneurs Swift et l’appel à Heat. Heat gère les machines. Kubernetes gère les applications.

### PaaS : une plateforme gérée par l’équipe

| Composant | Pourquoi ce choix |
|---|---|
| Docker et Kubernetes (k3s) | Versions figées dans des images. Kubernetes place les conteneurs et relance ceux qui tombent. k3s convient à une petite machine. |
| Helm | Décrit une version complète de l’application. |
| PostgreSQL | Transactions, unicité et historique pour les données structurées. |
| Kafka | Sépare l’envoi de la photo et son traitement, et absorbe les pics. |
| KEDA | Ajoute ou retire des instances de reconnaissance selon le retard dans Kafka, de une à trois. |
| Traefik | Point d’entrée HTTPS et répartition des requêtes. |
| Observabilité | Journaux, métriques, traces et alertes au même endroit. |

Nous parlons d’une plateforme « de type PaaS » : elle rend les mêmes services, mais c’est l’équipe qui l’installe et la maintient. Ce n’est pas un PaaS géré par un fournisseur.

### SaaS : l’application pour l’enseignant

L’interface web et les cinq services forment la partie SaaS. L’enseignant utilise un navigateur et reçoit un CSV, sans gérer d’infrastructure. C’est le modèle visé : nous n’affirmons pas qu’un service est hébergé et disponible aujourd’hui.

### Dimensionnement et coûts

Tout doit tenir sur un seul PC de 64 Gio, dans une machine virtuelle de 34 Gio et 12 processeurs virtuels.

| Élément | Mémoire | Processeurs virtuels |
|---|---|---|
| Machine de contrôle k3s | 4 Gio | 2 |
| Machine des services généraux, PostgreSQL et Kafka | 6 Gio | 2 |
| Machine de reconnaissance | 8 Gio | 4 |
| DevStack et système | 9 Gio | 4 |
| Réserve protégée | 5 Gio | – |

Le plan utilise 27 Gio et garde 18,71 % de marge ([coordination du PC](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/sprints/S01-18-integration-coordination.md)). Pour économiser la mémoire, la version prévue garde une seule instance de PostgreSQL et un seul broker Kafka. Une durée de conservation courte dans Swift réduit aussi le stockage. Les coûts réels, les pics de mémoire et les temps de reprise sur ce PC n’ont pas été mesurés.

**Deux choix assumés.** Nous avons préféré une IP flottante avec Traefik à Octavia. Les machines d’Octavia ne tiennent pas dans le plan mémoire et n’apportent pas de résilience sur un seul PC ([décision et essais](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-18.md)). Et comme tout repose sur un seul PC, une panne de ce PC arrête tout : ce projet ne peut pas démontrer une haute disponibilité matérielle ([décision 0002](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/decisions/0002-local-cloud.md)).

## 3. Le schéma PostgreSQL

Chaque service possède son schéma. Il n’y a ni clé étrangère ni écriture directe entre services. Le schéma complet est dans la [documentation technique](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/architecture/postgresql-schema.md) et dans les [migrations SQL](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/database/migrations).

![Tables principales des schémas students et attendance](figures/schema-fr.svg)

*Tables principales seulement. La liste officielle passe de students à attendance par REST, sans lien SQL. Les schémas recognition et notifications ne sont pas dessinés.*

| Schéma | Contenu |
|---|---|
| students | Étudiants, modules, inscriptions, listes officielles versionnées et références Swift des photos de référence. |
| attendance | Copie figée de la liste, séances, références des photos, signalements, revues, décisions, finalisation et audit. |
| recognition | Travaux et résultats détaillés de l’analyse. |
| notifications | Événements reçus et envoyés, pour éviter les doublons. |

### Les règles que la base protège

- **Aucune photo dans PostgreSQL.** Il n’existe pas de colonne pour les octets d’une image. La base garde le conteneur, l’identifiant de l’objet et son empreinte.
- **L’ordre officiel est conservé.** Chaque ligne a une position. Le CSV suit cette position, pas l’ordre des visages.
- **Jamais d’absence automatique.** Une proposition vaut P ou reste vide. Un A demande une décision humaine avec un motif.
- **Une seule finalisation par séance.** Un résultat qui arrive après la finalisation est refusé.
- **Une trace de chaque décision.** Le registre garde qui a décidé, quand et pourquoi.

Une erreur de concurrence a été trouvée pendant les tests : un résultat tardif pouvait passer avec une ancienne vue des données. La correction oblige les transactions à se croiser sur la ligne de la séance. Des tests avec de vraies transactions concurrentes la couvrent ([explication](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/architecture/postgresql-schema.md)).

## 4. Sécurité et RGPD

| Sujet | Ce qui existe | Ce qui manque |
|---|---|---|
| Accès | Droits par module, vérifiés auprès de Keystone à chaque requête. Comptes séparés pour l’enseignant, l’administrateur des listes et les services ([décision 0008](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/decisions/0008-access-rights.md)). | Les droits effectifs, le refus entre projets et la révocation n’ont pas été vérifiés sur l’application déployée. La décision 0008 attend encore une relecture. |
| Résultats de reconnaissance | Lecture limitée aux enseignants du module. | Un enseignant peut lire les résultats d’un collègue du même module. La limite au propriétaire de la séance reste à faire ([ticket 198](https://github.com/nine11-tech/CIRRUS/issues/198)). |
| Transport | Kafka est configuré avec TLS. La passerelle a été testée avec son certificat. | **PostgreSQL n’a pas de TLS dans la version actuelle.** Le refus du trafic en clair par la passerelle, la base et Kafka n’est pas prouvé sur DevStack. |
| Stockage | Le chiffrement de Swift et d’un disque PostgreSQL a été testé à part ([essai](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-16.md)). | Aucune preuve de données chiffrées, puis relues par un compte autorisé, sur le système réel. |
| Secrets | Secrets gardés hors de Git, avec un contrôle automatique du dépôt. | La copie de secours de l’autorité de certification du laboratoire n’a pas été vérifiée. |

### Données biométriques

Une photo de classe et l’empreinte d’un visage sont des données très sensibles. Nos règles sont dans le [document de confidentialité](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/security/privacy.md) et le [modèle de menaces](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/security/threat-model.md) :

- **Données synthétiques uniquement.** Aucun vrai étudiant, aucune vraie photo de classe.
- **Minimisation.** Aucune image ni empreinte de visage dans Kafka ou dans les journaux.
- **Décision humaine.** La machine propose, l’enseignant décide.
- **Conservation limitée.** Swift supprime l’objet à une date fixée. La base est nettoyée seulement après avoir constaté que l’objet a disparu ([28 tests](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-07.md)). Cela ne prouve pas l’effacement physique ni celui des sauvegardes.

**Nous n’affirmons pas que CIRRUS est conforme au RGPD.** Avant toute photo réelle, il manque l’accord de l’établissement, une base légale ou un consentement explicite, le nom du responsable du traitement, les durées de conservation, l’exercice des droits d’accès et d’effacement, l’étude de la nécessité d’une analyse d’impact et une solution d’appel sans biométrie. Tant que ces points manquent, l’usage de données réelles reste bloqué.

---

## 5. La démonstration

La démonstration suit une séance fictive de six étudiants. Le scénario contient volontairement un visage détecté deux fois, un visage inconnu, un cas ambigu et un étudiant non détecté.

[Capture finalisation : Total avant la finalisation dans la démonstration synthétique]

| Ordre officiel | 1 | 2 | 3 | 4 | 5 | 6 |
|---|---|---|---|---|---|---|
| Étudiant fictif | SYN-003 | SYN-001 | SYN-006 | SYN-002 | SYN-005 | SYN-004 |
| Décision | P | P | A | P | P | A |

Le parcours montre aussi les refus. Un fichier invalide est rejeté. Une revue incomplète bloque la finalisation, et l’export est impossible avant la validation. Les décisions du scénario sont dans le [fichier de référence](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/tests/fixtures/attendance/review-decisions.json).

Le mode d’emploi complet est dans le document **GUIDE-ENSEIGNANT.pdf**. La galerie **UI/index.html** montre toutes les étapes en images, sans connexion au cloud. L’interface est en anglais.

---

## 6. Résultats

Nous séparons trois niveaux de preuve. Un résultat d’un niveau ne prouve jamais le niveau suivant.

### Groupe 1 : prouvé en local

*Sur nos ordinateurs, avec des données synthétiques. Les cinq premières lignes portent sur la [PR 218](https://github.com/nine11-tech/CIRRUS/pull/218), révision `3deb333`, qui contient la nouvelle interface. Cette PR est un brouillon : elle n’est pas fusionnée, et les fusions du sprint 4 sont gelées par la [décision du 30 décembre](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8237541636).*

| Vérification | Résultat |
|---|---|
| Code web | 189 tests unitaires réussis. Contrôle des types réussi. |
| Parcours dans le navigateur | 56 tests réussis avec des réponses simulées, dont l’export prématuré refusé et les nouvelles tentatives. |
| Outil de recette | 56 tests réussis, aucun ignoré. Ils vérifient l’outil, pas le cloud. |
| Captures d’écran | 11 scénarios et 122 images : thèmes clair et sombre, trois tailles d’écran. |
| Export CSV | Six fichiers de 235 octets, identiques au [CSV attendu](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/tests/fixtures/attendance/expected-reviewed.csv). |
| Trois services HTTP ensemble | Students, la lecture de Recognition et Attendance produisent le CSV attendu avec un vrai PostgreSQL isolé. L’accès à Swift, à l’identité et aux résultats passe par des adaptateurs de test ([preuve partielle](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-10.md)). |
| Vitesse du modèle, 2 visages | 8,20 photos par seconde, 127,8 ms au 95e centile : cible provisoire atteinte ([PR 143, non fusionnée](https://github.com/nine11-tech/CIRRUS/pull/143)). |
| Vitesse du modèle, 32 visages | 0,93 photo par seconde, 1166,5 ms au 95e centile : **cible manquée**. L’image est une mosaïque fabriquée. |
| Images reproductibles | Six images (amd64) reconstruites de façon indépendante depuis la version publiée `4615b4d` donnent les mêmes empreintes que les images publiées. L’index de l’interface est identique ([comparaison](https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-8201506179)). |

L’intégration continue locale a réussi après une relance avec Python 3.12, OpenCV et des droits de fichiers corrects. Les contrôles web du tableau ont utilisé npm 11.19.0. Refaits le 31 décembre avec la version 12.2.0 fixée par le projet, sur la révision `e593a89` du même brouillon, ils réussissent : 193 tests unitaires, 56 dans le navigateur et 56 pour l’outil de recette.

Une petite [expérience de comparaison de visages](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-08.md) a donné six bonnes correspondances et deux inconnus rejetés, à partir d’une seule image synthétique. C’est un essai technique, pas une mesure de précision, et cette comparaison n’est pas intégrée au service.

### Groupe 2 : prouvé dans un essai isolé

*Une partie du système, testée seule. Certains essais ont utilisé le vrai DevStack, mais jamais l’application complète.*

| Essai | Résultat | Limite |
|---|---|---|
| [Services OpenStack](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-2/S02-17-live-run-2026-12-05.md), DevStack, 5 décembre | Keystone, Nova, Neutron, Glance, Swift et Heat répondent. Une petite machine virtuelle a démarré. Accès anonyme à Swift refusé. | Pas une réinstallation propre. |
| [Terraform](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-2/S02-18-live-terraform-2026-12-06.md), DevStack, 6 décembre | Deux conteneurs Swift privés créés. Seconde application : aucun changement. Six ressources réseau et image présentes. | Pas de machine ni d’application. |
| [Photo, Swift, Kafka, reconnaissance](https://github.com/nine11-tech/CIRRUS/issues/37#issuecomment-7916655218), DevStack, 21 décembre | Une image synthétique est passée par les vrais Keystone et Swift, puis par Kafka et le service de reconnaissance. Un seul événement de chaque type et aucun message en erreur. Accès interdits bien refusés. | Kafka et PostgreSQL étaient temporaires. Image sans visage, donc résultat « incomplet » attendu. Ni Kubernetes, ni revue, ni CSV. |
| [Adaptation à la charge](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-13.md), k3s temporaire | Retard de 120 messages : passage de 1 à 3 instances, puis retour à 1 après 171 s. | Un programme inactif remplaçait la reconnaissance. |
| [Passerelle](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-18.md) et [certificat](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-17-gateway-certificate.md) | 23 cas de routage corrects, 200 requêtes partagées 100/100. 28 cas de certificat conformes. | Services d’exemple, réseau local. |
| [TLS de Kafka](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-22-kafka-tls-k3s-2026-12-23.md), k3s temporaire | 11 cas sur 11 : trafic en clair et mauvais certificat refusés. | Pas sur DevStack. |
| [Chiffrement au repos](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-16.md) | Contenu chiffré dans Swift, données absentes en clair du disque PostgreSQL fermé, mauvaise clé refusée. | Données jetables et PostgreSQL 16, pas la version 18.7 du projet. |
| [Reprise de PostgreSQL et de Kafka](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-23.md) | PostgreSQL repris en 0,3 s environ, par promotion manuelle. Kafka : reprise de la lecture en 20 s environ, avec trois brokers. | Quelques lignes synthétiques. La version prévue a une seule instance de chaque. |
| [Option haute disponibilité du paquet Helm](https://github.com/nine11-tech/CIRRUS/pull/212), k3s jetable, 29 décembre | Séquence complète 25/25 et passage de la version simple à la version HA 13/13. Isolement d’une instance en 2 s. Sur 429 relevés, jamais plus d’une instance en écriture. | PR non fusionnée, option désactivée par défaut. Un seul nœud, pas sur DevStack, mémoire non mesurée. |
| [Nouvelles tentatives et doublons](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-05.md), Kafka temporaire | Doublons ignorés et messages invalides mis de côté. | Critère partiellement atteint. |
| [Observabilité](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-14.md) | Journaux, métriques, traces et alertes reliés par un même identifiant. | Adaptateurs synthétiques. |
| [Installation Helm](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-21.md), k3s local, 23 décembre | PostgreSQL, Kafka et la passerelle ont fonctionné. | **Aucun des cinq services n’a démarré** lors de cet essai. |
| [Installation Helm de l’application](https://github.com/nine11-tech/CIRRUS/issues/58#issuecomment-8124863284), k3s local, 27 décembre | `helm install` terminé en 5 min 20 s. Auth, Students, Attendance et son finaliseur, Notifications, la lecture de Recognition, l’interface, PostgreSQL et Kafka prêts derrière la passerelle (TLS 1.3, mauvais nom refusé). Les empreintes des 9 pods égalent les versions fixées. L’essai a trouvé la perte des sujets Kafka au redémarrage, corrigée par la [PR 210](https://github.com/nine11-tech/CIRRUS/pull/210). | Un seul nœud, Keystone synthétique, registre local et images construites avant la version publiée `4615b4d`. Le service de reconnaissance n’a pas démarré (ni nœud ni modèle). Aucun trafic Swift. |

### Groupe 3 : non prouvé sur DevStack

- **Application complète.** Aucun déploiement de l’application n’est prouvé, sur les deux installations propres demandées par notre plan.
- **Parcours réel.** Aucun trajet complet, de la photo au CSV, sur le système déployé.
- **Identification des étudiants.** Le service ne la fait pas encore, ni sur DevStack ni en local.
- **Images publiées.** Les sept images de conteneurs publiées contiennent l’ancienne interface. Aucune image publiée ne contient la nouvelle.
- **Modèle chargé.** Le service ne publie pas l’empreinte des fichiers réellement chargés. Nous n’avons pas de preuve acceptée du modèle utilisé en fonctionnement.
- **Rafale de photos.** La montée en charge et le compte exact des travaux restent à observer.
- **Sécurité en place.** TLS de bout en bout, chiffrement et suppression automatique des photos n’ont pas été vérifiés avec l’application. PostgreSQL n’a pas de TLS dans la version actuelle.
- **Pannes et retour arrière.** Aucun essai sur le PC désigné.
- **Recette finale.** Il manque les cibles de performance définitives, le parcours par une personne extérieure, la répétition à cinq, la vidéo et le test de la copie de secours.

## 7. Réponse aux concepts demandés

| Concept du [sujet](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/source/requirements.txt) | Ce que nous avons fait | Niveau de preuve |
|---|---|---|
| Microservices | Cinq services, contrats REST et événements | Local, puis essais partiels |
| Socle OpenStack | Six services vérifiés sur DevStack | Essai isolé |
| Docker et Kubernetes | Sept images publiées et un paquet Helm | Installation partielle, k3s local |
| IaaS, PaaS, SaaS | Choix justifiés en section 2 | Conception |
| Stockage Swift | Conteneurs privés, accès séparés, expiration | Essais isolés |
| PostgreSQL | Quatre schémas, migrations et audit | Local |
| Kafka | Quatre sujets, chacun avec une file d’erreurs | Essais isolés |
| Autoscaling | KEDA, de 1 à 3 instances | Essai isolé |
| Haute disponibilité | Reprise de PostgreSQL et Kafka testée à part | Essai isolé, un seul PC |
| Sécurité et RGPD | Keystone, secrets, TLS partiel, règles de données | Partiel, sans conformité affirmée |
| Observabilité | Journaux, métriques, traces, alertes | Données synthétiques |
| CI/CD | Contrôles automatiques et images construites | Déploiement automatique non prouvé |
| Coûts | Dimensionnement et conservation limitée | Coûts réels non mesurés |

## 8. Difficultés rencontrées

| Difficulté | Ce que nous avons fait |
|---|---|
| Swift et Heat étaient absents du DevStack de départ. | Ajout sur place le 5 décembre. La version diffère de celle fixée dans le dépôt : réinstallation propre à faire. |
| Une première copie de Terraform a créé deux conteneurs avec de mauvais noms. | Vérification qu’ils étaient vides, suppression ciblée, puis application du bon module. |
| Le groupe de sécurité supprimait les règles de sortie : machines sans accès extérieur. | Limite documentée. Une règle de sortie explicite est nécessaire. |
| Un accès limité à Swift renvoyait une erreur 500 le 21 décembre. | Ajout de deux réglages dans le composant d’authentification de Swift, puis essai réussi. |
| Une erreur de concurrence dans PostgreSQL laissait passer un résultat tardif. | Correction du verrouillage et tests avec des transactions simultanées. |
| Le premier test TLS de Kafka donnait un résultat trompeur. | Correction du test pour voir la vraie cause du refus, puis 11 cas réussis. |
| Un mot de passe avec un retour à la ligne bloquait les migrations. | Cause trouvée pendant l’essai Helm et ajoutée à la documentation. |
| Première intégration continue locale en échec : OpenCV absent, droits de fichiers trop larges. | Environnement corrigé, puis relance réussie. |
| La mémoire et le disque du PC limitent les essais. | Une seule instance de base et de broker, réserve protégée, contrôle avant chaque opération. L’analyse d’un arrêt brutal de VMware reste ouverte. |

Preuves : comptes rendus du [5 décembre](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-2/S02-17-live-run-2026-12-05.md), du [6 décembre](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-2/S02-18-live-terraform-2026-12-06.md), du [21 décembre](https://github.com/nine11-tech/CIRRUS/issues/148#issuecomment-7916672354), de l’[essai Helm](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-21.md) et de l’[essai TLS](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-22-kafka-tls-k3s-2026-12-23.md).

## 9. Prochaines étapes

1. **Identifier les étudiants** : ajouter la comparaison avec les étudiants inscrits, puis la mesurer sur des données autorisées.
2. **Protéger PostgreSQL** : ajouter TLS et prouver le refus des connexions en clair.
3. **Publier la nouvelle interface** dans de nouvelles images relues par l’équipe.
4. **Déployer sur DevStack** : préparer les trois machines, installer deux fois proprement, garder les preuves.
5. **Prouver le vrai parcours**, de la photo au CSV, puis une rafale où chaque travail est compté.
6. **Compléter les services** : lecture de l’événement par Attendance (ticket 188) et accès réservé au propriétaire de la séance (ticket 198).
7. **Tester les pannes** et le retour à une version précédente, puis fixer les cibles de vitesse sur le PC désigné.
8. **Finir la recette** : essai par une personne extérieure, répétition à cinq, vidéo de dix minutes, copie de secours testée.
9. **Obtenir les accords RGPD** avant toute donnée réelle.

---

## 10. Utilisation des outils d’IA

Le sujet autorise l’IA et demande les prompts de déploiement et de création du stockage avec Terraform. Ils sont en annexe. Les dossiers du projet et les réponses reçues nomment deux outils : **Claude**, d’Anthropic, et **OpenAI Codex**.

| Outil | Utilisation relevée dans les dossiers du projet et les réponses |
|---|---|
| Claude | R5 : la plupart de son travail, du 22 novembre au 30 décembre (détail ci-dessous). R1, avec Claude Code : mode REST de l’interface, environnement local de test et correction associée (R1, 21 décembre, modèle Opus 5.5). Aide à des relectures de code (R1). Présentation PowerPoint, présent rapport et guide en français (R1, 30 décembre). |
| OpenAI Codex | Service Attendance : code, tests et documentation ([R3](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-01.md)). Préparation de la reprise après panne (R3, 28 décembre). Répétition de l’installation du projet (R3, 11 décembre). Vérifications et relectures (R1). Répétition locale, captures et brouillon anglais de ce rapport (R1, 30 décembre). |

Deux tâches de R3, la [conservation des données](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-07.md) et l’[observabilité](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-3/S03-14.md), citent « un assistant de code OpenAI » sans nommer le produit.

### Réponse de R5

Ismail a [répondu le 30 décembre](https://github.com/nine11-tech/CIRRUS/issues/75#issuecomment-8237546678). Il a utilisé Claude pour la plupart de son travail :

- **Paquet Helm et plateforme** : paquet, contrôles, TLS, passerelle, KEDA, liaison des services, option HA.
- **Images et déploiement** : images reproductibles, kit du 3 janvier, contrôle du registre des images, correction de l’option `--verify`, publication et retour arrière.
- **Kafka et services** : sujets et contrôles, Notifications, correction du dossier de Kafka.
- **Intégration continue et outils** : fichier des versions, profils Compose, contrôles automatiques, contrôle des approbations et outil du point de contrôle.
- **Tests et répétitions** : tests, mutations, essais sur k3s local, reconstruction des images publiées.
- **Relectures et textes** : premières relectures des PR de l’équipe, brouillons de ses descriptions de PR et de ses commentaires. Il a lu et approuvé chaque texte avant sa publication.

Son contrôle, selon sa réponse : chaque changement a été testé par des commandes dans des conteneurs Linux, avec les résultats dans chaque PR. L’assistant n’a reçu ni vrais identifiants ni données d’étudiants. Il n’a rien déployé sur le PC désigné et n’a créé aucune ressource sur DevStack. Ismail a décidé chaque fusion. Anass a publié les images, pas l’assistant.

**En attente de réponse** à la [question du 30 décembre](https://github.com/nine11-tech/CIRRUS/issues/75#issuecomment-8236739421) : Khalid (assistant utilisé les 5 et 6 décembre), Hamza (nom exact de l’« assistant de code OpenAI ») et Anass (outils utilisés et pour quoi).

**Ce que les dossiers ne disent pas.** Ils ne nomment pas l’assistant qui a reçu les prompts du 5 décembre, ni celui utilisé pour Terraform le 6 décembre. Ils ne donnent pas la version exacte de Codex. Aucune trace d’utilisation de l’IA n’a été trouvée pour R4, ce qui ne prouve pas une absence d’utilisation.

**Ce que l’IA n’a pas fait.** La préparation de ce rapport et de la démonstration n’a rien déployé et n’a créé aucune ressource Swift. Les versions relevées pour l’essai du 6 décembre sont Terraform 1.17.1 et le fournisseur OpenStack 3.4.0.

---

## Annexe : prompts de déploiement et Terraform

Voici les huit extraits conservés dans l’[archive du 5 décembre 2026](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-2/S02-18-prompt-log-2026-12-06.md). Les heures sont en UTC. Les textes sont recopiés tels qu’ils ont été écrits, avec leurs fautes et leurs coupures. Ils portent sur l’environnement OpenStack existant, le contrôle des services et le démarrage d’une machine temporaire.

**14:31:18**

```text
yes already swift and heat was absent
```

**14:46:05**

```text
oki prepare the plan first based on deep search of trusted resources ...
```

**14:49:40**

```text
no we should find an easy method to do this without any frech vm or....
```

**18:23:08**

```text
i restarted the VM so start every thing now and wait unitil the envirment is ready and give me a to do list next tasks
```

**18:29:54**

```text
check now before starting if everything is ready if not give me the required command to do it
```

**18:49:47**

```text
FreeGiB TotalGiB
------- --------
105.26   475.82

SO WHATS NEXT
```

**18:50:16**

```text
oki start
```

**18:57:56**

```text
oki give me the plan for whats next
```

### Prompts Terraform du 6 décembre

<strong style="color:#c00000">À COMPLÉTER</strong> : texte original des prompts utilisés le 6 décembre pour créer les conteneurs Swift avec Terraform.

Ces prompts sont absents de l’archive disponible. Les commandes et les résultats sont conservés dans le [module Swift](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/infrastructure/terraform/swift-containers/main.tf) et le [compte rendu du 6 décembre](https://github.com/nine11-tech/CIRRUS/tree/9e62226b60dd0e12e006290cf1b05f7e49616ccd/docs/evidence/sprint-2/S02-18-live-terraform-2026-12-06.md), mais ils ne remplacent pas le texte demandé. Nous ne l’avons pas reconstitué.

*Les liens de ce rapport ouvrent le dépôt GitHub du projet, qui est public. Aucun compte n’est nécessaire.*
