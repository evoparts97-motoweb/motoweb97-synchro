"""Détection de l'allemand dans un bout de texte (une ligne / un paragraphe d'une fiche produit).

Deux avis combinés :
  1. les mots : fréquence de chaque mot en allemand / français / anglais (wordfreq) ;
     mot inconnu (marque, mot composé allemand) : umlaut, ß ou terminaison typiquement allemande ;
  2. la phrase entière : détecteur de langue lingua (allemand / français / anglais / italien / espagnol / néerlandais).
Un texte est déclaré allemand dès qu'il contient un mot nettement allemand et qu'il n'est pas majoritairement français.
Le seuil est volontairement sévère : mieux vaut traduire ou retirer une ligne de trop que laisser de l'allemand.
"""
import re
import unicodedata
from functools import lru_cache

from lingua import Language, LanguageDetectorBuilder
from wordfreq import zipf_frequency

_LANGUES = [Language.GERMAN, Language.FRENCH, Language.ENGLISH, Language.ITALIAN, Language.SPANISH, Language.DUTCH]
_DET = LanguageDetectorBuilder.from_languages(*_LANGUES).with_preloaded_language_models().build()

MOT = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿĀ-ž]+(?:-[A-Za-zÀ-ÖØ-öø-ÿĀ-ž]+)*")
# terminaisons et morceaux de mots composés typiquement allemands (mots absents du dictionnaire)
SUFFIXES_DE = re.compile(
    r"(ung|ungen|keit|heit|schaft|lich|isch|chen|werkzeug|gerät|geräte|satz|schraube|schrauben|mutter|muttern|"
    r"scheibe|scheiben|rohr|leitung|dichtung|lager|halter|halterung|deckel|kappe|kappen|stück|stücke|teil|teile|"
    r"zylinder|kolben|ventil|feder|federn|kette|ketten|rad|räder|zahn|blech|gummi|kabel|stecker|schalter|"
    r"spiegel|griff|griffe|hebel|pumpe|filter|einsatz|nieten|niet|trenn|werk|zeug|bar|los|frei|fest|voll|"
    r"artig|mäßig|weise|stoff|stahl|guss|aufnahme|verschluss|schutz|abdeckung|befestigung|verlängerung)$")
DEBUTS_DE = re.compile(r"^(ver|zer|ent|ge|be|ab|an|auf|aus|ein|nach|vor|zu|zusammen|über|unter|durch|um|mit)"
                       r"[a-zäöüß]{4,}(en|t|st|et|te|ten)$")
MOTS_DE_COURTS = {'und', 'für', 'mit', 'der', 'die', 'das', 'den', 'dem', 'ein', 'eine', 'einer', 'eines', 'einem',
                  'ist', 'sind', 'nicht', 'bei', 'oder', 'aus', 'von', 'vom', 'zum', 'zur', 'auf', 'nur', 'auch',
                  'wird', 'werden', 'kann', 'können', 'bitte', 'beachten', 'achtung', 'hinweis', 'passend',
                  'geeignet', 'inkl', 'inklusive', 'stück', 'stk', 'paar', 'satz', 'farbe', 'größe', 'grösse',
                  'maße', 'gewicht', 'inhalt', 'länge', 'breite', 'höhe', 'durchmesser', 'ausführung',
                  'lieferumfang', 'ohne', 'schwarz', 'weiß', 'weiss', 'blau', 'grün', 'gelb', 'silber', 'chrom',
                  'verchromt', 'rechts', 'vorne', 'hinten', 'oben', 'unten', 'jede', 'jeder', 'sowie', 'zwischen',
                  'gegen', 'unter', 'über', 'nach', 'vor', 'bis', 'als', 'wie', 'wenn', 'sich', 'diese', 'dieser',
                  'dieses', 'sehr', 'mehr', 'hohe', 'hoher', 'hohes', 'hochwertig', 'hochwertige', 'hochwertiger',
                  'qualität', 'hersteller', 'herstellers', 'zubehör', 'motorrad', 'motorräder', 'motorrads',
                  'fahrzeug', 'fahrzeuge', 'werkzeug', 'zoll', 'gewinde'}
# mots qui sonnent allemand mais sont courants dans nos fiches françaises (marques, termes techniques)
FAUX_AMIS = {'pro', 'mm', 'je', 'material', 'original', 'roller', 'motor', 'filter', 'kit', 'set', 'racing', 'stop',
             'box', 'top', 'super', 'sport', 'standard', 'universal', 'premium', 'kawasaki', 'honda', 'yamaha', 'suzuki',
             'ktm', 'bmw', 'ducati', 'triumph', 'aprilia', 'harley', 'davidson', 'vespa', 'piaggio', 'peugeot', 'kymco',
             'sym', 'mbk', 'derbi', 'gilera', 'husqvarna', 'beta', 'sherco', 'gasgas', 'polaris', 'jmp', 'daytona',
             'motul', 'elf', 'castrol', 'ngk', 'brembo', 'ebc', 'sbs', 'ferodo', 'did', 'rk', 'afam', 'jt', 'regina',
             'hiflofiltro', 'champion', 'bosch', 'osram', 'philips', 'stahlbus', 'büse', 'louis', 'held', 'probiker',
             'highway', 'shad', 'givi', 'kappa', 'oxford', 'tourmax', 'polo', 'lsl', 'abm', 'wunderlich', 'hepco',
             'becker', 'sw', 'motech', 'touratech', 'kellermann', 'koso', 'daytona', 'shin', 'yo', 'puig', 'ermax',
             'malossi', 'polini', 'stage6', 'athena', 'wiseco', 'vertex', 'all', 'balls', 'pivot', 'works', 'tecnium',
             'hel', 'goldfren', 'trw', 'lucas', 'newfren', 'vesrah', 'galfer', 'hm', 'gs', 'rs', 'gt',
             'max', 'mini', 'maxi', 'basic', 'line', 'ultra', 'extra', 'plus', 'alu', 'carbon', 'inox', 'titan',
             'hydro', 'tech', 'flex', 'grip', 'mega', 'turbo', 'kombi', 'combi', 'duo', 'trio', 'quattro', 'start',
             'online', 'design', 'look', 'style', 'team', 'edition', 'limited', 'black', 'white', 'red', 'blue',
             'adventure', 'enduro', 'cross', 'trial', 'scooter', 'quad', 'atv', 'utv', 'bike', 'moto', 'kart', 'topcase', 'strom', 'vstrom', 'ab',
             'an', 'in', 'am', 'im', 'so', 'es', 'e', 'x', 'bis', 'vor', 'nach', 'unter', 'über', 'gut', 'neu', 'alle'}


# noms de modèles / marques de deux-roues qui sont des mots allemands : jamais traduits
MODELES = {'simson', 'schwalbe', 'spatz', 'habicht', 'sperber', 'star', 'stern', 'duo', 'mz', 'etz', 'ts', 'etz', 'saxon',
           'baghira', 'mastiff', 'skorpion', 'zündapp', 'zundapp', 'bergsteiger', 'falconette', 'combinette', 'kreidler',
           'florett', 'flory', 'hercules', 'prima', 'supra', 'puch', 'maxi', 'monza', 'cobra', 'jawa', 'nsu', 'quickly',
           'horex', 'heinkel', 'adler', 'sachs', 'dkw', 'awo', 'imme', 'victoria', 'triumph', 'express', 'rixe', 'göricke',
           'goricke', 'miele', 'panther', 'mars', 'bmw', 'kompressor', 'boxer', 'enfield', 'king', 'kong', 'wild', 'roller',
           'motorroller', 'troll', 'berlin', 'wiesel', 'rex', 'luxxon', 'speedfight', 'kisbee', 'ludix', 'vivacity',
           'tweet', 'django', 'metropolis', 'satelis', 'geopolis', 'jet', 'force', 'trekker', 'buxy', 'zenith', 'elyseo',
           'elystar', 'citystar', 'pulsion', 'belville', 'streetzone', 'peugeot', 'suzuki', 'yamaha', 'honda', 'kawasaki',
           'swm', 'sym', 'mash', 'brixton', 'orcal', 'kymco', 'gasgas', 'ktm', 'husaberg', 'sherco', 'rieju', 'derbi',
           'aprilia', 'gilera', 'piaggio', 'vespa', 'benelli', 'mondial', 'malaguti', 'italjet', 'beta', 'fantic', 'tgb',
           'daelim', 'hyosung', 'keeway', 'generic', 'baotian', 'rex', 'jonway', 'znen', 'kreidler', 'motowell', 'pegasus',
           'motobi', 'bullit', 'hero', 'bluroc', 'hunt', 'spirit', 'lucky', 'explorer', 'quadro', 'qooder', 'niu', 'silence',
           'super', 'soco', 'segway', 'horwin', 'zontes', 'voge', 'cfmoto', 'qj', 'macbor', 'ksr', 'worx', 'grs', 'ural'}


def _norm(t):
    return unicodedata.normalize('NFC', t).strip()


NEUTRES = set()            # complété à l'exécution : marques des fiches (vendor), noms relus par Claude/Florent


def ajouter_neutres(mots):
    NEUTRES.update(m.lower() for m in mots if m)
    classe_mot.cache_clear()


@lru_cache(maxsize=500000)
def classe_mot(lw):
    """'fr', 'de' ou '' (neutre) pour un mot en minuscules."""
    if len(lw) < 2 or lw.isdigit():
        return ''
    zde, zfr, zen = zipf_frequency(lw, 'de'), zipf_frequency(lw, 'fr'), zipf_frequency(lw, 'en')
    if zfr >= 2.0 and zfr - max(zde, zen) >= 0.8:
        return 'fr'
    if lw in FAUX_AMIS or lw in MODELES or lw in NEUTRES:   # marque, modèle, terme technique, mot ambigu : neutre
        return ''
    if lw in MOTS_DE_COURTS:
        return 'de'
    if zde >= 1.0 and zde - max(zfr, zen) >= 1.0:
        return 'de'
    if max(zde, zfr, zen) < 1.0 and len(lw) >= 5:   # mot inconnu : mot composé allemand ?
        if re.search('[äöüß]', lw) or SUFFIXES_DE.search(lw) or DEBUTS_DE.search(lw) or 'sch' in lw:
            return 'de'
        if len(lw) >= 7:                              # sinon on demande à lingua (fiable sur les mots composés)
            conf = {r.language: r.value for r in _DET.compute_language_confidence_values(lw)}
            if conf.get(Language.GERMAN, 0) >= 0.6:
                return 'de'
    return ''


def mots_allemands(texte):
    """Renvoie (mots allemands, mots français) du texte."""
    de, fr = [], []
    for m in MOT.findall(texte):
        for w in m.split('-'):
            if len(w) <= 4 and w.isupper() or (len(w) <= 6 and sum(ch.isupper() for ch in w[1:]) >= 2):
                continue                     # sigle (VW, BVF, StVZO…) : neutre
            c = classe_mot(w.lower())
            if c == 'de':
                de.append(w)
            elif c == 'fr':
                fr.append(w)
    return de, fr


# étiquettes allemandes en début de ligne (« Material: », « Farbe: »…)
ETIQUETTE_DE = re.compile(r"^[\s\-·•*]*(material|farbe|maße|masse|inhalt|länge|breite|höhe|gewicht|ausführung|"
                          r"lieferumfang|hinweis|achtung|passend|geeignet|durchmesser|gewinde|größe|grösse|menge|"
                          r"stückzahl|zustand|oberfläche|anschluss|ausf|abmessungen|einbaulage|bauart|typ)\s*:", re.I)


def statut(texte):
    """'de' = phrase allemande (à traduire en entier) ; 'mixte' = phrase française contenant des mots allemands
    (à corriger mot à mot) ; '' = rien d'allemand."""
    t = _norm(texte)
    if not MOT.search(t):
        return ''
    if ETIQUETTE_DE.search(t):
        return 'de'
    de, fr = mots_allemands(t)
    if not de:
        return ''        # aucun mot allemand reconnu (noms, références, mots français) : rien à traduire ni à retirer
    if len(de) > len(fr):
        return 'de'
    return 'mixte'         # phrase française avec des mots allemands : on remplace les mots, pas la phrase


def est_allemand(texte):
    """Vrai s'il reste la moindre trace d'allemand (phrase ou mot)."""
    return statut(texte) != ''


if __name__ == '__main__':
    import sys
    for l in sys.stdin:
        print(repr(statut(l)), mots_allemands(l), l.rstrip())
