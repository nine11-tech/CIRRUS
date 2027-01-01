# Script de démonstration CIRRUS — dix minutes

Public de la soutenance du cours « Architecture des services cloud ». La
démonstration suit une séance, de la prise de photo à l’export P/A. Dans la
répétition locale, le navigateur utilise le service worker MSW, un PNG
synthétique de 1 × 1 pixel, la séance `synthetic-session` et les six inscrits
de `synthetic-roster` v1. Les cartons « Répétition CIRRUS » servent de voix
off écrite pour cette répétition. Pour la soutenance, suivre les mêmes
repères avec les preuves de déploiement obtenues en S04-18.

Sources et préparation. [Brief officiel](../source/requirements.docx) ·
[Critères S04-13](../../roadmap.html#s04-13) ·
[Guide enseignant](../guides/enseignant.md) ·
[Répétition sur PR #153](../evidence/sprint-4/S04-13-S04-16-integration.md) ·
[Historique PR #133](../evidence/sprint-4/S04-13.md)

## Conduite de la démonstration

Les heures ci-dessous sont des repères de lecture depuis le début de la vidéo.
Les pauses servent à montrer l’écran et à lire les cartons. Les temps de
traitement se mesurent à part. Terminer les cartons à 09:45 pour garder
15 secondes de marge avant la limite de 10:00.

| Temps | À montrer et à dire pendant la répétition | Preuve à substituer sur DevStack |
| --- | --- | --- |
| 00:00–00:45 | Ouvrir l’interface web. Présenter l’objectif et la photo synthétique. Expliquer qu’un enseignant prend une photo de classe dans un cadre institutionnel autorisé et qu’un appel non biométrique est prévu. | Présenter la séance de test et la photo synthétique autorisée pour la soutenance. |
| 00:45–01:45 | Choisir **Synthetic teacher**, **Synthetic module** puis `synthetic-session`. Ouvrir la liste officielle et montrer les six inscrits du snapshot versionné. | Montrer la connexion Keystone et le module accessible à cet enseignant, puis le snapshot de la séance. |
| 01:45–02:35 | Cliquer **Choose a classroom photo**, sélectionner `synthetic-classroom.png` et montrer le formulaire. Expliquer que l’interface reçoit le fichier que l’enseignant a préparé. | Montrer la sélection et la soumission du fichier depuis l’interface déployée. |
| 02:35–03:25 | Cliquer **Upload photo**. Montrer le reçu `demo-photo-1`, puis les états transitoires. Afficher l’exemple `object_ref` de `photo.stored`. Swift est le stockage objet prévu pour les octets, avec conteneur privé et rétention ; ACL et chiffrement au repos prévus (à dire seulement si la preuve S04-18 le montre). | Montrer le reçu, les métadonnées et la référence de l’objet privé correspondant. Utiliser des traces sans octets ni secrets. |
| 03:25–04:25 | Montrer **Completed** et l’identifiant du résultat. Expliquer qu’en déploiement un modèle entraîné issu de Hugging Face compare les visages aux références autorisées. Ici les détections sont tirées du scénario synthétique, indépendamment des pixels. | Montrer les états du vrai traitement, la version du modèle et le résultat du job corrélé. |
| 04:25–05:25 | Lire les exemples JSON versionnés `photo.stored`, `recognition.completed` et `attendance.generated`. Dans l’ordre causal, le premier déclenche le travail, le deuxième porte les références du résultat, le dernier suit la finalisation. Kafka découple les étapes et absorbe les pointes de charge. Montrer les cinq services et leurs responsabilités. | Montrer les événements du broker pour cette séance et leur corrélation. Les messages transportent des références et métadonnées, sans photo ni embedding. |
| 05:25–07:05 | Ouvrir **Open human review**. Montrer l’identifiant du résultat et le snapshot. Le résultat fournit les propositions de présence, qui sont rapprochées de la liste administrative. Résoudre le connu et son doublon, puis l’inconnu et l’ambiguïté. Expliquer que PostgreSQL conserve les inscrits, les listes, les métadonnées et références Swift des photos, les résultats de présence et l’audit. | Montrer les données structurées et l’audit de la séance, et vérifier le lien au snapshot officiel sans exposer de données sensibles. |
| 07:05–08:10 | Saisir P/A et un motif pour chacun. Montrer Gamma, présent après un appel fictif malgré une non-détection, et les confirmations individuelles de Zeta et Delta. Cliquer **Review final decisions**. Le total attendu est 4 P et 2 A. | Montrer la revue signée par un acteur autorisé et les mêmes règles de validation. |
| 08:10–09:15 | Cliquer **Finalize attendance**, saisir le motif et cliquer **Confirm finalization**. Montrer l’ordre officiel et le tableau en lecture seule. Cliquer **Download finalized attendance CSV**, puis comparer `attendance.csv` octet par octet. | Montrer l’audit de finalisation et télécharger l’export de la même séance, avec le résultat de comparaison réel. |
| 09:15–10:00 | Afficher le CSV téléchargé et le résultat de comparaison. Conclure avec la frontière entre répétition et déploiement, puis rappeler la vérification finale S04-18 et l’enregistrement S04-19. | Montrer les preuves vérifiées du flux, l’architecture déployée et ses limites sur l’hôte désigné. |

Pour reproduire les choix à l’écran, utiliser les
[décisions du scénario](../../tests/fixtures/attendance/review-decisions.json)
et le [CSV de référence](../../tests/fixtures/attendance/expected-reviewed.csv).
Afficher les exemples Kafka depuis les fichiers
[`photo.stored`](../../tests/fixtures/contracts/kafka/valid/photo.stored.json),
[`recognition.completed`](../../tests/fixtures/contracts/kafka/valid/recognition.completed.json)
et [`attendance.generated`](../../tests/fixtures/contracts/kafka/valid/attendance.generated.json).

Les endpoints sont actuellement en HTTP simple ([#148](https://github.com/nine11-tech/CIRRUS/issues/148)) et le chart S03-19 ([#162](https://github.com/nine11-tech/CIRRUS/pull/162)) ne contient pas encore de workloads.

## Carton d’architecture pour la soutenance

- **Services et données.** `auth` s’appuie sur Keystone, `students` fournit la
  liste officielle, `recognition` traite la photo, `attendance` rapproche les
  résultats, recueille la revue et produit l’export. `notifications` intervient
  après finalisation selon les règles de diffusion. Chaque service accède à
  ses données via sa frontière. PostgreSQL garde des données structurées.
- **IaaS, plateforme et application.** Justifier le socle IaaS DevStack
  (Keystone pour l’IAM, Nova pour les VM, Neutron pour le réseau, Glance pour
  les images, Swift pour les objets et Heat pour l’orchestration). Docker
  conditionne les services. Kubernetes comme couche de plateforme (PaaS),
  avec ordonnancement, n’est à dire que si la preuve S04-18 le montre ;
  sinon, présenter la réplication comme prévue. Le parcours web est le service
  applicatif (SaaS) destiné à l’enseignant.
- **Capacité et continuité.** Appuyer la présentation de l’autoscaling de
  reconnaissance, de la réplication, de l’équilibrage de charge et de la
  reprise sur des mesures de déploiement. Un seul hôte physique demeure un
  domaine de panne. Montrer le dimensionnement et la rétention Swift comme
  leviers de coût et de ressources.
- **Sécurité et exploitation.** Relier les droits Keystone, les secrets,
  la rétention et les protections prévues — TLS, chiffrement au repos et ACL —
  aux preuves autorisées (à dire seulement si la preuve S04-18 le montre). Situer la conformité RGPD, l’appel alternatif et la revue
  humaine. Montrer le pipeline CI/CD de build, tests et déploiement, puis
  les journaux, métriques, traces et alertes du parcours observé.

Le schéma déployé, le rapport technique avec les prompts réellement utilisés
pour le déploiement et le stockage Terraform, et le support de soutenance sont
des livrables distincts du scénario. Pour le direct, retrouver la procédure
de sauvegarde de démonstration et la vidéo finale dans
[S04-19](../../roadmap.html#s04-19).
