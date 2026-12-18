# CIRRUS · Soutenance préliminaire

Modifier [diapositives.json](diapositives.json) pour le texte, les durées, les notes des orateurs et le contenu du schéma. Le PPTX exporté contient des formes et textes éditables ainsi que les notes de chaque diapositive. Le PDF partage la mise en page et conserve du texte sélectionnable. [Traçabilité et préparation de la version finale](../../../tests/e2e/S04-12-soutenance-preliminaire.md)

Depuis la racine du worktree, utiliser les outils locaux déjà installés. L’export a été réalisé avec Python 3.14, python-pptx 0.6.18, WeasyPrint 70.0, Pillow, Fontconfig, Liberation Sans et Poppler. Aucun gestionnaire de dépendances ne s’exécute pendant l’export.

```sh
python3 apps/web/s04-12/exporter.py --output .local/S04-12
mkdir -p .local/S04-12/previews
pdftoppm -r 96 -png .local/S04-12/CIRRUS-soutenance-preliminaire.pdf .local/S04-12/previews/slide
```

Les fichiers générés restent dans `.local/S04-12/` pendant l’examen de [#154](https://github.com/nine11-tech/CIRRUS/issues/154). Pour partager les fichiers de revue entre worktrees, passer le chemin absolu du répertoire `.local/S04-12/` du dépôt principal à `--output`.
