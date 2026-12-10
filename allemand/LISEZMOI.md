# Allemand sur les fiches produits : nettoyage + garde quotidienne (10/12/2026)

Demande de Florent : plus aucune trace d'allemand sur aucune fiche, de façon sûre et durable.

## Origine
Fiches Larsson : textes repris du catalogue Mike, qui donne la version allemande quand la française manque.
La traduction du 05/12 (traduire_larsson.py) ne portait que sur une liste figée de 861 SKU, d'où des fiches oubliées
(ex. riveteur Daytona LAR-7220239).

## Outil (dossier .github/workflows)
- Workflow « Nettoyage de l'allemand sur les fiches » : nettoyage_allemand.yml + nettoyage_allemand.py +
  detecteur_allemand.py + traductions_allemand.json.
- Lit les 70 133 fiches : titre, description (y compris tableau des motos compatibles), SEO, textes des photos,
  options, type de produit, métachamps texte (hors tarif).
- Détection : fréquence des mots en allemand / français / anglais (wordfreq) + lingua pour les mots composés inconnus.
  Marques (champ « marque » des fiches) et noms relus (clé « noms ») jamais traduits.
- Phrase allemande -> traduite en entier ; phrase française avec un mot allemand -> seul le mot est remplacé.
- Ordre : table relue par Claude (2 117 phrases « modèles » où les nombres sont {0}, {1}…, 618 mots, 22 expressions,
  244 noms protégés) -> traduction automatique opus-mt-de-fr pour une phrase inconnue (acceptée seulement si plus
  d'allemand et mêmes nombres) -> sinon ligne retirée. Jamais de traduction automatique d'un mot seul (contresens).
  Titre jamais vidé. Tableau des motos : un mot inconnu est gardé et signalé (on ne supprime pas un modèle).
- Lignes anglaises « Made in Japan » etc. traduites (clé « remplacements_exacts »).
- Modes : rapport (rien n'est écrit ; liste allemand/a_relire.json et a_relire_mots.json) / corriger (écrit,
  sauvegarde des anciens textes en pièce jointe du passage pendant 90 jours, puis relit tout le catalogue :
  allemand/controle.json).
- Garde quotidienne : chaque jour 10 h 47 UTC (6 h 47 Guadeloupe), mode corriger, seulement si ce dossier contient
  le fichier garde_active (activée le 10/12/2026 avec l'accord de Florent ; supprimer le fichier pour l'arrêter).

## Passage du 10/12/2026 (accord de Florent)
- 9 617 fiches corrigées : 5 258 phrases traduites (table relue), 22 593 mots traduits, aucune ligne retirée.
- Noms de modèles officiels gardés (Transalp, Sixdays, Biposto, Schwalbe, Elefant, Spezial, Luxus…).

## Ajouter des traductions
1. Lancer le workflow en mode rapport.
2. Traduire allemand/a_relire.json (phrases) et allemand/a_relire_mots.json (mots).
3. Compléter traductions_allemand.json (clés « modeles », « mots », « expressions », « noms »), le déposer dans
   .github/workflows (Add file > Upload files), relancer en mode rapport (doit afficher 0) puis corriger.
