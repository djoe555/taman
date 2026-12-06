# Taman · ثمن

Les prix du jour au Maroc (carburant avec prévision, or, change), avec un bulletin audio en darija, français, arabe, anglais et espagnol.

Prototype : les chiffres affichés sont des exemples réalistes, pas les cours du jour.

Site : https://djoe555.github.io/taman/

## Bulletin audio automatique

Chaque matin, GitHub Actions (`.github/workflows/bulletin.yml`) lance `scripts/bulletin.py` :
il lit `data/prix.json`, rédige le bulletin en 5 langues et génère un MP3 par phrase
avec des voix neuronales (voix marocaines `ar-MA` pour la darija et l'arabe).
Le site lit `audio/manifest.json` ; sans MP3, il utilise la voix du téléphone.

Lancer à la main : onglet **Actions › Bulletin audio du jour › Run workflow**.
