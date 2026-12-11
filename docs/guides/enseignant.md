# Guide d’utilisation CIRRUS pour l’enseignant

Ce guide suit une séance de démonstration, avec six étudiants fictifs et un
fichier image synthétique. Les libellés en gras reprennent l’interface, qui
est en anglais. Le parcours illustré est vérifié sur le frontend de la
[PR #153](https://github.com/nine11-tech/CIRRUS/pull/153). Les captures du
déploiement et la vérification de ce guide par un testeur indépendant seront
produites en [S04-18](../../roadmap.html#s04-18).
[Preuves des vérifications locales](../evidence/sprint-4/S04-13-S04-16-integration.md)

Pour rejouer l’exemple, ouvrir l’application locale en suivant la
[procédure web](../../apps/web/README.md#run-the-teacher-replay), puis suivre
les étapes ci-dessous à partir de **Teacher sign-in**. Utiliser uniquement
les données fictives fournies. Pour une classe réelle, attendre
l’autorisation institutionnelle et suivre les règles de protection des données
et la procédure d’appel non biométrique prévues par l’établissement.
[Confidentialité](../security/privacy.md)

## 1. Se connecter

Dans **Teacher identity**, choisir **Synthetic teacher**, puis cliquer sur
**Sign in**. Cette sélection simule l’authentification. En déploiement,
l’authentification et l’attribution des droits relèvent de Keystone.

![Écran Teacher sign-in avec Synthetic teacher sélectionné et bouton Sign in](assets/S04-16/01-connexion.png)

## 2. Choisir le module et la séance

Sélectionner **Synthetic module** dans **Module**, cliquer sur **Load sessions**
puis choisir `synthetic-session` dans **Attendance session**. Cliquer sur
**Open official roster**.

![Sélecteurs Module et Attendance session remplis](assets/S04-16/02-module-seance.png)

## 3. Vérifier la liste officielle

L’écran **Session and official roster** doit afficher `synthetic-session`,
`synthetic-roster` v1 et six inscrits. Vérifier les identifiants et l’ordre de
la liste avant de poursuivre. **View current official roster**, accessible
depuis l’écran des modules, sert à consulter la liste courante du module.
Le rapprochement et l’export se fondent sur la version affichée dans la séance.
Si la séance ou la liste est incorrecte, revenir avec **Back to modules**.
Signaler une incohérence de la liste au responsable des présences avant de
traiter la photo.

![Liste officielle des six étudiants fictifs dans l’ordre de la séance](assets/S04-16/03-liste-officielle.png)

## 4. Envoyer une photo

Cliquer sur **Choose a classroom photo**. Dans **Classroom photo**, sélectionner
un JPEG, PNG ou WebP non vide de 10 Mio maximum. L’exemple utilise
`synthetic-classroom.png`, une image de 1 × 1 pixel. Enregistrer le fichier
fictif sur le poste, le sélectionner, puis cliquer sur **Upload photo**. **Continue to sample** depuis la liste ouvre le parcours
distinct des scénarios préenregistrés.
[Télécharger le PNG synthétique](assets/S04-16/synthetic-classroom.png)

![Formulaire Classroom photo upload avec le PNG fictif sélectionné](assets/S04-16/04-photo.png)

## 5. Suivre le traitement

Après **Photo received**, repérer l’identifiant du reçu. L’écran passe par
**Waiting for recognition job…**, **Queued**, **Processing** puis
**Completed. The result is ready for human review.** Les états intermédiaires
peuvent défiler rapidement. Pendant le suivi, **Uploading the photo…**
peut rester visible avec le reçu et l’état du job. Lorsque le résultat
s’affiche, cliquer sur **Open human review**. Le scénario local simule ces états et les détections.

![Reçu demo-photo-1 et état Processing dans le navigateur](assets/S04-16/05a-traitement.png)

![État Completed, résultat demo-job-1-result et bouton Open human review](assets/S04-16/05b-reconnaissance.png)

## 6. Revoir chaque détection et chaque présence

1. Vérifier que **Human attendance review** indique le résultat de la photo
   et le snapshot de la séance.
2. Dans **Detection flags**, résoudre chaque signalement. Attribuer la
   détection à un étudiant de la liste sur preuve, ou choisir
   **Exclude detection** si l’identité ne peut pas être établie. Motiver
   chaque choix. Dans l’exemple, la détection d’Alpha et son doublon
   reviennent à Alpha, l’inconnue à Beta et l’ambiguë à Epsilon.
3. Dans **Individual attendance decisions**, choisir **Present (P)** ou
   **Absent (A)** et saisir un motif pour chaque étudiant. Pour chaque A,
   cocher **Confirm absence for …** après avoir saisi le motif. Si le motif
   change, cocher à nouveau. Vérifier une non-détection par un moyen
   autorisé, par exemple un appel. Une séance sans visage détecté exige
   aussi **Manual verification reason** avant les décisions individuelles.
4. Saisir **Session review reason** et cliquer sur **Review final decisions**.
   La revue fictive conclut à 4 P et 2 A.

![Signalements résolus, incluant le doublon, l’inconnu et l’ambiguïté](assets/S04-16/06a-revue-signalements.png)

![Six décisions motivées et confirmations individuelles des deux absences](assets/S04-16/06b-revue-decisions.png)

Les choix exacts et leurs motifs sont disponibles dans
[la revue de référence](../../tests/fixtures/attendance/review-decisions.json).

## 7. Finaliser et télécharger le CSV

Vérifier le total de **Attendance finalization**. Utiliser **Back to review**
pour corriger la revue. Si elle est correcte, cliquer sur **Finalize
attendance**, saisir **Finalization reason**, puis cliquer sur
**Confirm finalization**. La séance passe en lecture seule.

![Dialogue Confirm attendance finalization avec motif renseigné](assets/S04-16/07-finalisation.png)

Dans **Authorized CSV export**, vérifier que le tableau comporte une ligne
par inscrit dans l’ordre officiel. Cliquer sur **Download finalized attendance
CSV**, puis retrouver `attendance.csv` dans les téléchargements du navigateur.
Le fichier contient les colonnes `student_id,student_name,status` et les valeurs
`P` ou `A`. Remettre le fichier uniquement aux destinataires autorisés selon
la procédure de l’établissement.

![Tableau final dans l’ordre officiel et indication CSV download started](assets/S04-16/08-export.png)

## Récupérer après un incident

| Si l’écran affiche… | Action |
| --- | --- |
| **Synthetic teacher identities could not be loaded** | Cliquer sur **Retry loading identities**. Pour une session expirée ou un refus, vérifier la connexion et les droits au module auprès du responsable. |
| **No modules are assigned to this synthetic identity** | Se déconnecter (**Sign out**) et choisir l’identité de démonstration autorisée. Pour un compte réel, demander la vérification de l’affectation au module. |
| Un fichier invalide ou un refus de validation de l’envoi | Choisir un fichier conforme. Si le serveur simulé refuse le contenu, utiliser **Choose another photo** quand ce bouton est proposé. |
| Une erreur avant le reçu avec **Retry** | Rester dans la page et cliquer sur **Retry**. Le navigateur réutilise la sélection et la même tentative d’envoi. |
| Un reçu suivi d’une erreur ou de **Recognition is still pending** | Cliquer sur **Retry** pour relancer la recherche ou la lecture du job associé au reçu. Garder son identifiant si l’erreur persiste. Tant que le job reste en attente, l’écran peut seulement proposer la relance du traitement et les actions de session. |
| **Recognition failed** ou **Recognition is incomplete** | La revue et l’export restent bloqués. Cliquer sur **Choose another photo** pour revenir au champ **Classroom photo**, qui reçoit le focus, puis sélectionner un fichier autorisé. Suivre l’appel prévu par l’établissement si nécessaire. |
| **Complete the review** | Ouvrir les liens du résumé, compléter les motifs et confirmer chaque absence. Renvoyer la revue. |
| Une revue ou une confirmation devenue obsolète | Si **Open current review** est proposé, recharger la dernière révision. Cette action remplace le brouillon local. Revérifier les décisions et le résultat avant de confirmer de nouveau. Si le résultat de la photo a changé, vérifier la séance avant de reprendre le parcours. |
| L’export est introuvable ou refusé | Vérifier l’état final de la séance et la permission d’export. Après **CSV download started**, vérifier aussi les téléchargements du navigateur. |

## Droits d’accès et actualisation

- Chaque action dépend des droits sur le module de la séance. Le compte fictif
  **Synthetic teacher · review only** dispose des droits de lecture des
  résultats et de revue. L’envoi, la finalisation et l’export exigent leurs
  permissions propres. **Synthetic teacher · unassigned** ne dispose d’aucun module.
- Tant que la page est ouverte, **Back to review** conserve le brouillon.
  Une actualisation, une fermeture de l’onglet ou une réinitialisation via
  **Reset demo** revient à la connexion et efface l’état local de l’exercice,
  y compris le fichier sélectionné, la progression, la revue et la finalisation. Un fichier déjà téléchargé reste sur le poste.
- **Sign out** ferme la session d’interface. Une reconnexion dans le même
  onglet ne restaure ni l’écran du job ni l’export déjà finalisé. Un job
  encore en attente peut bloquer un nouvel envoi. Pour recommencer l’exercice
  local, se reconnecter puis utiliser **Reset demo**.
- Ces limites d’état concernent la simulation en mémoire. La reprise et
  les droits du déploiement seront vérifiés en
  [S04-18](../../roadmap.html#s04-18).

[Preuve de la vérification locale](../evidence/sprint-4/S04-16.md)
