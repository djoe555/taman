# Taman · ثمن — le journal du Maroc

Site : https://djoe555.github.io/taman/

Chaque matin, GitHub Actions (`.github/workflows/edition.yml`) produit une édition :

1. **Collecte** : titres des médias marocains (flux RSS, avec source et lien), météo (Open-Meteo),
   horaires de prière (AlAdhan), change (open.er-api.com), prix saisis dans `data/prix.json`.
2. **Rédaction** par Claude (secret `ANTHROPIC_API_KEY`) : titres et résumés dans ses propres mots,
   et le texte radio de l'édition, en darija, français, arabe, anglais et espagnol.
3. **Voix** par ElevenLabs (secret `ELEVENLABS_API_KEY`) : un MP3 continu par langue.
   Sans clé, voix neuronales Microsoft gratuites.
4. **Publication** : MP3 en release GitHub `edition-AAAA-MM-JJ`, flux podcast `podcast/<langue>.xml`,
   site déployé sur GitHub Pages.

Réglages (voix, flux, villes, modèles) : `config/taman.json`.
Lancer à la main : **Actions › Édition Taman › Run workflow**.
