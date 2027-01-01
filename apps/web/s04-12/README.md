# CIRRUS · Soutenance préliminaire

Modifier [diapositives.json](diapositives.json) pour le texte, les durées, les notes des orateurs et le contenu du schéma. Le PPTX exporté contient des formes et textes éditables ainsi que les notes de chaque diapositive. Le PDF partage la mise en page et conserve du texte sélectionnable. [Traçabilité et préparation de la version finale](../../../tests/e2e/S04-12-soutenance-preliminaire.md)

Depuis la racine du worktree, utiliser les outils locaux déjà installés. L’export a été réalisé avec Python 3.14, python-pptx 0.6.18, WeasyPrint 70.0, Pillow, Fontconfig, Liberation Sans et Poppler. Aucun gestionnaire de dépendances ne s’exécute pendant l’export. L’export est une étape manuelle : ces outils ne figurent dans aucun fichier de verrouillage du dépôt et aucun test ni job CI ne lance l’export. Il n’est donc pas encore reproductible à partir du dépôt seul.

```sh
python3 apps/web/s04-12/exporter.py --output .local/S04-12
mkdir -p .local/S04-12/previews
pdftoppm -r 96 -png .local/S04-12/CIRRUS-soutenance-preliminaire.pdf .local/S04-12/previews/slide
```

Les fichiers générés restent dans `.local/S04-12/` pendant l’examen de [#154](https://github.com/nine11-tech/CIRRUS/issues/154). Pour partager les fichiers de revue entre worktrees, passer le chemin absolu du répertoire `.local/S04-12/` du dépôt principal à `--output`.

## Répétitions du 11 au 14 janvier 2027

[Questions du jury](jury.md) · [Critères, écarts et preuves](../../../tests/e2e/S04-12-soutenance-preliminaire.md)

R1 donne le départ. R5 lance un chronomètre continu et R1 relève le temps de R5. Inclure chaque transition dans le créneau qui se termine. Les questions, la vidéo et les tests en salle se chronomètrent séparément.

| Voix | Diapos | Temps par diapo en secondes | Créneau | Total | Relais |
| --- | --- | --- | --- | --- | --- |
| R1 Abderrahman | 1–3 | 40 / 55 / 55 | 00:00–02:30 | 2:30 | Où tourne le parcours ? |
| R2 Khalid | 4–7 | 35 / 30 / 25 / 30 | 02:30–04:30 | 2:00 | Qui possède les données ? |
| R3 Hamza | 8–9 | 55 / 65 | 04:30–06:30 | 2:00 | Que signifie une détection ? |
| R4 Anass | 10–11 | 65 / 55 | 06:30–08:30 | 2:00 | Comment tester en charge ? |
| R5 Ismail | 12–14 | 65 / 65 / 80 | 08:30–12:00 | 3:30 | Rendre la main à R1 pour la démo. |

- **11 janvier** — Lire à cinq, puis enchaîner sans pause. R1 relève les écarts aux quatre relais. Chaque intervenant rattache ses chiffres à une preuve et retire toute conclusion sans source.
- **12 janvier** — Rejouer les 12 minutes avec projection depuis le fond de salle. R2 vérifie les schémas, R3 la lisibilité du CSV expurgé, R4 les limites du jeu et R5 les dix repères vidéo. Fin de voix à 09:45, durée encodée ≤ 600 s. Toute répétition simulée porte son étiquette.
- **13 janvier** — Faire un passage chronométré et simuler successivement la perte du direct et du lecteur hors ligne. R5 relève les délais. R1 tire une question par personne, réponse en 20 secondes avec sa source.
- **14 janvier** — Filage complet à cinq sur le matériel de projection. R1 contrôle la version, les durées et les supports disponibles avec R5. Reprendre tout créneau dépassé, puis refaire le passage entier. Consigner les limites qui restent pour le 15.

Après chaque passage, consigner date, révision, présents, temps réels R1 à R5, total, dérive, correction et résultat du nouvel essai. Répétition collective **A CONFIRMER #73**.

## Secours pendant les tests en salle

Seuils proposés pour la salle, indépendants des critères de performance. La vidéo demandée au programme conserve son propre créneau. Les captures ne remplacent aucun livrable.

1. **Direct sur le PC désigné.** Avant projection, R2 et R5 vérifient la santé et la version. R1 contrôle la séance synthétique autorisée, les droits et la désactivation des simulations. R4 vérifie l’entrée et R3 la référence CSV. Montrer dépôt, reçu Swift, résultat, traces Kafka, rapprochement PostgreSQL, revue motivée et export. A CONFIRMER #61 et #79. Si un prérequis manque, si la mauvaise séance apparaît, si un refus inattendu survient ou si rien ne progresse pendant 30 s, R1 coupe le direct et annonce le passage à la vidéo. Ne jamais forcer une validation ou relancer aveuglément un dépôt.
2. **Vidéo hors ligne.** R5 ouvre la copie validée avec le rapport, empreinte vérifiée, son et lecture intégrale testés, ≤ 600 s. R1 annonce la recette et reprend au chapitre pertinent de la diapo 14. Si la copie manque, diffère, est illisible, sans son ou ne démarre pas en 10 s, passer aux captures. La répétition MSW reste exclue. Vidéo et restauration **A CONFIRMER #80**.
3. **Captures locales.** R1 montre uniquement une série autorisée, expurgée et datée du même passage, avec révision et identifiant de recette. R2 explique reçu et métadonnées Swift, R4 le résultat, R5 les événements, R3 le rapprochement, R1 la revue et le CSV comparé. Captures **A CONFIRMER #79**. Sans preuve exploitable, revenir au schéma cible de la diapo 6 et nommer les étapes non démontrées.

Au moindre risque de divulgation, masquer immédiatement la projection et écarter le support concerné. Reprendre uniquement avec un support vérifié. R2/R5 réservent la restauration à une fenêtre autorisée et isolée après les deux recettes. R1 consigne incident, heure et support utilisé.
