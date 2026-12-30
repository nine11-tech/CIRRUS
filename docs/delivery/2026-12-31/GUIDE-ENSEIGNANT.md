# CIRRUS

**Guide de l’enseignant · Groupe 5 · 31 décembre 2026**

## Suivre une séance de démonstration

Ce guide suit une séance fictive de six étudiants. L’interface est en anglais : les noms des boutons sont donc gardés en anglais, **en gras**.

- **Sans rien installer** : ouvrir **UI/index.html** dans un navigateur. Cette galerie montre chaque étape en images. Elle ne contacte pas le cloud.
- **Pour manipuler l’application** : la démonstration interactive est lancée par le groupe sur son ordinateur. Elle n’est pas dans l’archive.

**À savoir.** Les étudiants sont fictifs et les réponses sont scriptées. La reconnaissance réelle n’identifie pas encore les étudiants. La mention **Synthetic demo** doit être visible en haut de chaque page. N’utilisez jamais de vraie photo d’étudiant.

## 1. Se connecter

Dans **Teacher identity**, choisir **Synthetic teacher**, puis cliquer sur **Sign in**. Ce choix simule la connexion. Dans la version prévue sur le cloud, Keystone vérifie l’identité et les droits.

## 2. Choisir le module et la séance

1. Choisir le module proposé dans **Module**.
2. Pour consulter la liste du module, cliquer sur **View current official roster**, puis revenir avec **Back to modules**.
3. Cliquer sur **Load sessions** et choisir la séance dans **Attendance session**.
4. Cliquer sur **Open official roster**.

## 3. Vérifier la liste officielle

Vérifier les six étudiants et leur ordre avant de continuer. La feuille finale suivra exactement cet ordre. Si la séance ou la liste est fausse, cliquer sur **Back to modules**.

[Capture guide-liste : Liste officielle de la séance fictive]

## 4. Envoyer une photo

1. Cliquer sur **Choose a classroom photo**.
2. Choisir d’abord le fichier invalide de démonstration : un message d’erreur doit s’afficher.
3. Choisir ensuite l’image synthétique fournie par le groupe. Le format doit être PNG ou JPEG, avec une taille maximale de 10 Mio.
4. Cliquer sur **Upload photo**.

[Capture guide-photo : Image synthétique prête à être envoyée]

Le bouton **Continue to sample** ouvre un autre parcours, avec des exemples déjà préparés.

## 5. Attendre le résultat

L’écran affiche **Processing**, puis **Completed. The result is ready for human review.** Cliquer alors sur **Open human review**. En cas d’échec, s’arrêter et lire le message.

## 6. Vérifier chaque visage et chaque étudiant

[Capture guide-revue : Écran de revue avant les décisions]

**Les visages, dans Detection flags.** Attribuer chaque visage à un étudiant ou choisir **Exclude detection**, avec un motif. Dans l’exemple :

| Visage | Décision du scénario |
|---|---|
| face-known | SYN-001 |
| face-duplicate | SYN-001 : même étudiant, une seule ligne |
| face-unknown | SYN-002, identité vérifiée à la main |
| face-ambiguous | SYN-005, et non SYN-004 |

**Les étudiants, dans Individual attendance decisions.** Choisir **Present** ou **Absent** pour chacun et écrire un motif. Chaque absence demande en plus une case de confirmation. Un visage absent de la photo ne prouve pas une absence : dans l’exemple, SYN-003 n’est pas détecté, mais un appel confirme sa présence.

Pour finir, remplir **Session review reason** et cliquer sur **Review final decisions**. Si un champ manque, l’application affiche **Complete the review** et bloque la suite.

## 7. Finaliser et télécharger le CSV

1. Comparer le total et l’ordre avec le tableau ci-dessous. Pour corriger, cliquer sur **Back to review**.
2. Si tout est juste, cliquer sur **Finalize attendance**, écrire un motif dans **Finalization reason**, puis cliquer sur **Confirm finalization**. La feuille devient non modifiable.
3. Cliquer sur **Download finalized attendance CSV**.
4. Vérifier le fichier : une ligne par étudiant, dans l’ordre officiel, avec P ou A.
5. Cliquer sur **Sign out**. **Reset demo** remet la démonstration à zéro.

[Capture guide-finalisation : Confirmation de la finalisation]

| Ordre officiel | 1 | 2 | 3 | 4 | 5 | 6 |
|---|---|---|---|---|---|---|
| Étudiant fictif | SYN-003 | SYN-001 | SYN-006 | SYN-002 | SYN-005 | SYN-004 |
| Décision | P | P | A | P | P | A |

Total attendu : quatre présents et deux absents. Aucune détection ne marque automatiquement un étudiant absent.

## En cas de problème

| Message | Que faire |
|---|---|
| Fichier refusé | Choisir un fichier PNG ou JPEG de 10 Mio maximum. |
| **No modules are assigned to this synthetic identity** | Cliquer sur **Sign out** et choisir **Synthetic teacher**. |
| **Recognition is still pending** | Cliquer sur **Retry**. |
| **Recognition failed** ou **Recognition is incomplete** | La revue et l’export restent bloqués. Cliquer sur **Choose another photo**. |
| **Complete the review** | Suivre les liens du message, remplir les motifs et confirmer chaque absence. |
| **Open current review** est proposé | La revue a changé. Recharger la dernière version, puis revérifier toutes les décisions. |

Fermer ou actualiser la page efface l’exercice en cours. Un CSV déjà téléchargé reste sur l’ordinateur.
