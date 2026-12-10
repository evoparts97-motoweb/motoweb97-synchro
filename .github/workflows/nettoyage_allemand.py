# VERSION 4 du 10/12/2026 (table relue par Claude : 2117 phrases, 618 mots, expressions, noms protégés, « Made in … »)
"""Cherche l'allemand sur TOUTES les fiches produits (SIFAM, Larsson, autres) et le remplace par du français.

Champs contrôlés : titre, description (y compris le tableau des motos compatibles), titre et description SEO,
textes alternatifs des photos, noms et valeurs d'options, type de produit, métachamps texte (hors tarif).

Deux cas :
  - phrase allemande (« Für Massivnieten ») : traduite en entier ;
  - phrase française avec un mot allemand (« Kit carburateur Keyster Kurzsatz », tableau des motos
    « FJR 1300 ABS Automatik ») : seul le mot est remplacé (Kurzsatz -> jeu réduit, Automatik -> automatique).
Ordre des sources de traduction :
  1. table relue (traductions_allemand.json, même dossier) : phrases exactes, « modèles » où les nombres sont
     remplacés par {0}, {1}…, lignes à retirer, mots, noms à ne jamais traduire (modèles de motos, marques) ;
  2. traductions automatiques déjà faites (allemand/traductions_auto.json, gardées d'un passage à l'autre) ;
  3. phrases seulement : traduction automatique allemand -> français (modèle Helsinki-NLP/opus-mt-de-fr, sur la machine
     GitHub), acceptée seulement si le résultat n'est plus de l'allemand, garde les mêmes nombres et a une longueur normale
     (jamais pour un mot isolé : hors contexte, trop de contresens) ;
  4. sinon la ligne (ou le mot) est RETIRÉ de la description : jamais d'allemand laissé en ligne.
     Exceptions : un titre n'est jamais vidé (seul le mot allemand est retiré) ; dans le tableau des motos compatibles,
     un mot inconnu est gardé (on ne supprime pas un modèle de moto) et signalé au rapport pour être ajouté à la table.
Les marques des fiches (champ « marque ») ne sont jamais traduites.

Modes (variable MODE) :
  rapport  : rien n'est écrit sur le site ; liste des textes allemands + propositions de traduction automatique
             dans allemand/ (déposé dans le dépôt pour relecture) ;
  corriger : écrit les fiches corrigées (sauvegarde de l'ancien texte en pièce jointe du passage), puis relit tout
             le catalogue et compte ce qui reste (doit être 0).
Variables : SHOPIFY_SHOP, SHOPIFY_CLIENT_ID, SHOPIFY_CLIENT_SECRET, MODE, TRADUCTION_AUTO (1 = autorisée, défaut 1),
            MAX_ECRITURES (défaut 30000).
"""
import gzip
import html
import json
import os
import re
import sys
import time
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

ICI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ICI)
from detecteur_allemand import statut, mots_allemands, ajouter_neutres, MOT   # noqa: E402
from sync_sifam import Shopify, log                                          # noqa: E402

MODE = os.environ.get('MODE', 'rapport')
TRAD_AUTO = os.environ.get('TRADUCTION_AUTO', '1') == '1'
MAX_ECRITURES = int(os.environ.get('MAX_ECRITURES', '30000'))
SORTIE = os.environ.get('DOSSIER_SORTIE', 'allemand')
os.makedirs(SORTIE, exist_ok=True)

NOMBRE = re.compile(r'\d+(?:[.,]\d+)?')
PUCE = re.compile(r'^([\s\-–·•*>]+)')
BLOCS = {'p', 'div', 'li', 'ul', 'ol', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'td', 'th', 'tr', 'table', 'tbody', 'thead',
         'summary', 'details', 'dd', 'dt', 'dl', 'br', 'hr', 'section', 'blockquote', 'figcaption', 'img'}
ETIQUETTES_SEULES = r'(?:attention|remarque|note|important|avertissement|conseil|info|remarques|nota|à noter)\s*:?'
MF_TEXTE = ('single_line_text_field', 'multi_line_text_field')
MF_IGNORES = ('tarif', 'global')        # tarif = interne, jamais affiché ; global = SEO (contrôlé à part)


def resume(*lignes):
    f = os.environ.get('GITHUB_STEP_SUMMARY')
    if f:
        with open(f, 'a', encoding='utf-8') as s:
            s.write('\n'.join(lignes) + '\n')
    for l in lignes:
        log(l)


def lire_json(chemin, defaut):
    try:
        with open(chemin, encoding='utf-8') as f:
            return json.load(f)
    except FileNotFoundError:
        return defaut


def ecrire_json(chemin, data):
    with open(chemin, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=1, sort_keys=not isinstance(data, list))


def espaces(t):
    return re.sub(r'\s+', ' ', (t or '').replace('\xa0', ' ')).strip()


def modele_de(t):
    """« Maße: 25 x 52 mm » -> (« Maße: {0} x {1} mm », ['25', '52'])."""
    nums = []

    def rep(m):
        nums.append(m.group(0))
        return '{%d}' % (len(nums) - 1)
    return NOMBRE.sub(rep, t.replace('{', '(').replace('}', ')')), nums


def separer_puce(t):
    m = PUCE.match(t)
    puce = m.group(1) if m else ''
    return puce, t[len(puce):].strip()


# ------------------------------------------------------------------ traductions
class Traducteur:
    def __init__(self, marques=()):
        table = lire_json(os.path.join(ICI, 'traductions_allemand.json'), {})
        self.exact = {espaces(k): v for k, v in table.get('traductions', {}).items()}
        try:      # première table (05/12/2026)
            with gzip.open(os.path.join(ICI, 'traductions_larsson.json.gz'), 'rt', encoding='utf-8') as f:
                for de, fr in json.load(f)['traductions'].items():
                    self.exact.setdefault(espaces(de), fr)
        except FileNotFoundError:
            pass
        self.modeles = {}
        for de, fr in table.get('modeles', {}).items():
            if set(re.findall(r'\{\d+\}', de)) >= set(re.findall(r'\{\d+\}', fr)):
                self.modeles[espaces(de)] = fr
        self.retirer = {espaces(x) for x in table.get('a_retirer', [])}
        self.exacts = {espaces(k): v for k, v in table.get('remplacements_exacts', {}).items()}   # ex. « Made in Japan »
        self.mots = {k.lower(): v for k, v in {**table.get('motos', {}), **table.get('mots', {})}.items()}
        self.expressions = sorted(table.get('expressions', {}).items(), key=lambda kv: -len(kv[0]))   # les plus longues d'abord
        noms = set(table.get('noms', [])) | set(table.get('noms_de_modeles', []))
        mots_marques = set()
        for m in marques:
            mots_marques.update(MOT.findall(m or ''))
        ajouter_neutres(noms | mots_marques)
        self.auto = lire_json(os.path.join(SORTIE, 'traductions_auto.json'), {})     # cache des traductions automatiques
        self.manque = Counter()            # phrases allemandes sans traduction relue (par modèle)
        self.exemple = {}
        self.manque_mots = Counter()       # mots allemands sans traduction relue
        self.exemple_mots = {}
        self._mt = None

    # -- phrases
    def cherche(self, texte):
        """Traduction relue d'une phrase (sans puce), '' = à retirer, None = inconnue."""
        if texte in self.retirer:
            return ''
        if texte in self.exact:
            return self.exact[texte]
        m, nums = modele_de(texte)
        if m in self.retirer:
            return ''
        if m in self.modeles:
            try:
                return self.modeles[m].format(*nums)
            except (IndexError, KeyError, ValueError):
                return None
        return None

    def note_manque(self, texte, handle):
        m, _ = modele_de(texte)
        self.manque[m] += 1
        self.exemple.setdefault(m, (texte, handle))

    def note_mot(self, mot, contexte, handle):
        self.manque_mots[mot] += 1
        self.exemple_mots.setdefault(mot, (contexte[:200], handle))

    # -- traduction automatique
    def mt(self, textes):
        """Traduit automatiquement ce qui n'est pas encore dans le cache (self.auto).
        Les textes longs sont traduits phrase par phrase (le modèle tronque au-delà de ~400 mots-unités)."""
        a_faire = [t for t in dict.fromkeys(textes) if t and t not in self.auto]
        if not (a_faire and TRAD_AUTO):
            return
        morceaux = {}
        for t in a_faire:
            morceaux[t] = [x for x in re.split(r'(?<=[.!?;])\s+(?=[A-ZÄÖÜ0-9•·\-])', t) if x.strip()] if len(t) > 250 else [t]
        unites = [u for us in morceaux.values() for u in us if u not in self.auto]
        try:
            self._mt_lots(list(dict.fromkeys(unites)))
        except Exception as e:           # la traduction automatique n'est qu'une aide : on continue sans
            log('Traduction automatique indisponible :', str(e)[:300])
        for t, us in morceaux.items():
            if len(us) > 1 and all(self.auto.get(u) for u in us):
                self.auto[t] = ' '.join(self.auto[u] for u in us)
        ecrire_json(os.path.join(SORTIE, 'traductions_auto.json'), self.auto)

    def _mt_lots(self, a_faire):
        if self._mt is None:
            log('Chargement du modèle de traduction automatique…')
            from transformers import MarianMTModel, MarianTokenizer
            import torch
            torch.set_num_threads(os.cpu_count() or 4)
            nom = 'Helsinki-NLP/opus-mt-de-fr'
            self._mt = (MarianTokenizer.from_pretrained(nom), MarianMTModel.from_pretrained(nom).eval(), torch)
        tok, mod, torch = self._mt
        debut = time.time()
        a_faire = sorted(a_faire, key=len)
        for i in range(0, len(a_faire), 32):
            lot = a_faire[i:i + 32]
            with torch.no_grad():
                enc = tok(lot, return_tensors='pt', padding=True, truncation=True, max_length=256)
                out = mod.generate(**enc, num_beams=3, max_new_tokens=400)
            for src, o in zip(lot, tok.batch_decode(out, skip_special_tokens=True)):
                self.auto[src] = o.strip()
            if (i // 32) % 25 == 0:
                log(f'traduction automatique : {i + len(lot)}/{len(a_faire)} ({int(time.time() - debut)} s)')
            if (i // 32) % 200 == 199:
                ecrire_json(os.path.join(SORTIE, 'traductions_auto.json'), self.auto)

    @staticmethod
    def valide(src, fr):
        """Traduction automatique d'une phrase acceptable ?"""
        if not fr or statut(fr) == 'de':
            return False
        if not (0.35 <= len(fr) / max(len(src), 1) <= 3.0):
            return False
        if Counter(NOMBRE.findall(src.replace(',', '.'))) - Counter(NOMBRE.findall(fr.replace(',', '.'))):
            return False                                   # un nombre (cote, référence) a disparu ou changé
        if re.search(r'(\b\w+\b)(\W+\1\b){3,}', fr):      # répétition anormale
            return False
        return True

    def mot_fr(self, mot):
        """Traduction d'un mot isolé : table relue uniquement (la traduction automatique d'un mot seul, hors contexte,
        donne trop de contresens : « Speichenrad » -> « roue de salive »). None = inconnu."""
        return self.mots.get(mot.lower())


# ------------------------------------------------------------------ découpage du HTML
JETON = re.compile(r'(<[^>]+>)')


def nom_balise(tag):
    m = re.match(r'</?\s*([a-zA-Z0-9]+)', tag)
    return m.group(1).lower() if m else ''


def segments(html_txt):
    """Découpe la description : ('tag', balise) ou ('run', [pièces], dans_tableau_motos).
    Un « run » = texte continu entre deux balises de bloc (les balises en ligne <strong>, <a>, <span>… en font partie)."""
    out, run, compat = [], [], 0
    for piece in JETON.split(html_txt or ''):
        if not piece:
            continue
        if piece.startswith('<'):
            nb = nom_balise(piece)
            if nb in BLOCS:
                if run:
                    out.append(('run', run, compat > 0))
                    run = []
                if nb == 'details' and not piece.startswith('</') and 'mw-compat' in piece:
                    compat += 1
                elif nb == 'details' and piece.startswith('</') and compat:
                    compat -= 1
                out.append(('tag', piece))
            else:
                run.append(piece)
        else:
            run.append(piece)
    if run:
        out.append(('run', run, compat > 0))
    return out


def texte_de(run):
    return espaces(html.unescape(''.join(p for p in run if not p.startswith('<'))))


def remplacer_mot(texte, mot, fr):
    """Remplace le mot entier (un mot collé à un nombre compte : « typ811 », « 2Serie »)."""
    def rep(m):
        avant = ' ' if fr and m.start() > 0 and texte[m.start() - 1].isdigit() else ''
        apres = ' ' if fr and m.end() < len(texte) and texte[m.end()].isdigit() else ''
        return avant + fr + apres
    nouveau = re.sub(r'(?<![A-Za-zÀ-ÖØ-öø-ÿ])' + re.escape(mot) + r'(?![A-Za-zÀ-ÖØ-öø-ÿ])', rep, texte)
    return re.sub(r'[ \t]{2,}', ' ', nouveau) if not fr else nouveau


# ------------------------------------------------------------------ correction
class Correcteur:
    def __init__(self, trad):
        self.t = trad
        self.stats = Counter()

    def mots(self, texte, handle, phase, peut_retirer):
        """Remplace les mots allemands d'un texte français. Renvoie le texte (inchangé en phase collecte)."""
        if phase == 'ecrire':
            for exp, fr in self.t.expressions:
                if exp in texte:
                    texte = re.sub(r'(?<![A-Za-zÀ-ÖØ-öø-ÿ])' + re.escape(exp) + r'(?![A-Za-zÀ-ÖØ-öø-ÿ])', fr, texte)
        de, _ = mots_allemands(texte)
        if not de:
            return texte
        nouveau = texte
        for mot in dict.fromkeys(de):
            fr = self.t.mot_fr(mot) if phase == 'ecrire' else self.t.mots.get(mot.lower())
            if fr is None:
                if phase == 'collecte':
                    self.t.note_mot(mot, texte, handle)
                    continue
                if not peut_retirer:
                    self.stats['mot non traduit (gardé)'] += 1
                    continue
                fr = ''
                self.stats['mot retiré'] += 1
            else:
                self.stats['mot traduit'] += 1
            nouveau = remplacer_mot(nouveau, mot, fr)
        return nouveau

    def phrase(self, texte, handle, phase):
        """Phrase allemande -> français ('' = retirer). Phase collecte : None si inconnue (notée)."""
        puce, coeur = separer_puce(texte)
        if not coeur:
            return texte
        fr = self.t.cherche(coeur)
        if fr is None:
            fr = self.t.cherche(texte)
            if fr is not None:
                puce = ''              # la traduction de la ligne complète contient déjà sa puce
        if fr is not None:
            self.stats['phrase traduite (table)'] += 1
        elif phase == 'collecte':
            self.t.note_manque(coeur, handle)
            return None
        else:
            auto = self.t.auto.get(coeur)
            if auto and Traducteur.valide(coeur, auto):
                fr = auto
                self.stats['phrase traduite (auto)'] += 1
            else:
                self.stats['phrase retirée'] += 1
                return ''
        if fr and statut(fr):          # un mot allemand resté dans la traduction
            fr = self.mots(fr, handle, phase, peut_retirer=True)
        return (puce + fr) if fr else ''

    def ligne(self, texte, handle, phase, vide_permis=False):
        """Titre, SEO, texte alternatif, option… Renvoie (nouveau texte, changé)."""
        t = espaces(texte)
        st = statut(t) if t else ''
        if not st:
            return texte, False
        if st == 'de':
            fr = self.phrase(t, handle, phase)
            if fr is None:
                return texte, False
            if not fr and not vide_permis:     # un titre n'est jamais vidé : on retire seulement les mots allemands
                fr = self.mots(t, handle, phase, peut_retirer=True)
        else:
            fr = self.mots(t, handle, phase, peut_retirer=True)
        fr = espaces(fr)
        return fr, fr != t

    def description(self, body, handle, phase):
        sortie, change = [], False
        for s in segments(body):
            if s[0] == 'tag':
                sortie.append(s[1])
                continue
            _, run, compat = s
            txt = texte_de(run)
            puce, coeur = separer_puce(txt)
            if not compat and coeur in self.t.exacts:      # ligne courante en anglais (« Made in Japan »…)
                sortie.append(html.escape(puce + self.t.exacts[coeur], quote=False))
                change = True
                continue
            st = statut(txt) if txt else ''
            if not st:
                sortie.append(''.join(run))
                continue
            change = True
            if compat or st == 'mixte':   # mot à mot, pièce par pièce (on garde <strong>, <span data-m>…)
                pieces = [p if p.startswith('<') else
                          html.escape(self.mots(html.unescape(p), handle, phase, peut_retirer=not compat), quote=False)
                          for p in run]
                sortie.append(''.join(pieces))
                continue
            fr = self.phrase(txt, handle, phase)
            if fr is None:     # collecte
                sortie.append(''.join(run))
                continue
            sortie.append(html.escape(fr, quote=False))
        if not change:
            return body, False
        nouveau = ''.join(sortie)
        # blocs devenus vides, étiquettes seules (« Attention : » sans suite)
        for _ in range(3):
            nouveau = re.sub(r'<(p|li|h[1-6]|div|dd|dt)\b[^>]*>(\s|<br\s*/?>|&nbsp;|[-–·•*:])*</\1>', '', nouveau)
            nouveau = re.sub(r'<(ul|ol|dl)\b[^>]*>\s*</\1>', '', nouveau)
        nouveau = re.sub(r'<p>\s*' + ETIQUETTES_SEULES + r'\s*</p>(?=\s*(<h[1-6]|$))', '', nouveau, flags=re.I)
        return nouveau, nouveau != body


# ------------------------------------------------------------------ catalogue
def exporter(shop):
    q = '''{ products { edges { node {
          id handle title vendor status productType descriptionHtml
          seo { title description }
          options { id name optionValues { id name } }
          media { edges { node { ... on MediaImage { id alt } } } }
          metafields { edges { node { namespace key type value } } }
        } } } }'''
    for essai in range(30):
        r = shop.gql('mutation($q: String!) { bulkOperationRunQuery(query: $q) { bulkOperation { id } userErrors { message } } }', {'q': q})
        ue = r['bulkOperationRunQuery']['userErrors']
        if not ue:
            break
        if 'progress' in json.dumps(ue).lower() and essai < 29:    # une autre lecture groupée est en cours : on attend
            time.sleep(60)
            continue
        raise RuntimeError(ue)
    op_id = r['bulkOperationRunQuery']['bulkOperation']['id']
    while True:
        time.sleep(10)
        op = shop.gql('query($id: ID!) { node(id: $id) { ... on BulkOperation { status errorCode url objectCount } } }', {'id': op_id})['node']
        if op['status'] in ('COMPLETED', 'FAILED', 'CANCELED', 'EXPIRED'):
            break
    if op['status'] != 'COMPLETED':
        raise RuntimeError(f"export Shopify en échec : {op['status']} {op.get('errorCode')}")
    produits = {}
    if not op.get('url'):
        return produits
    with urllib.request.urlopen(op['url'], timeout=1800) as r:
        for ligne in r:
            n = json.loads(ligne)
            if 'handle' in n:
                n['media'], n['metafields'] = [], []
                produits[n['id']] = n
            elif '__parentId' in n and n['__parentId'] in produits:
                if 'namespace' in n:
                    produits[n['__parentId']]['metafields'].append(n)
                elif n.get('id', '').startswith('gid://shopify/MediaImage'):
                    produits[n['__parentId']]['media'].append(n)
    return produits


def analyser(produits, cor, phase):
    """Renvoie ({pid: modifications}, constats par champ, exemples)."""
    modifs, constats, exemples = {}, Counter(), defaultdict(list)

    def constat(champ, h):
        constats[champ] += 1
        if len(exemples[champ]) < 40:
            exemples[champ].append(h)

    for pid, p in produits.items():
        h, m = p['handle'], {}
        for champ, cle in (('titre', 'title'), ('type de produit', 'productType')):
            if statut(espaces(p.get(cle))):
                constat(champ, h)
            t, c = cor.ligne(p.get(cle) or '', h, phase)
            if c:
                m[cle] = t
        body = p.get('descriptionHtml') or ''
        nb, c = cor.description(body, h, phase)
        if c or (phase == 'collecte' and any(s[0] == 'run' and statut(texte_de(s[1])) for s in segments(body))):
            constat('description', h)
        if c:
            m['descriptionHtml'] = nb
        seo = p.get('seo') or {}
        if statut(espaces(seo.get('title'))) or statut(espaces(seo.get('description'))):
            constat('SEO', h)
        st, c1 = cor.ligne(seo.get('title') or '', h, phase)
        sd, c2 = cor.ligne(seo.get('description') or '', h, phase, vide_permis=True)
        if c1 or c2:
            m['seo'] = {**({'title': st} if c1 else {}), **({'description': sd} if c2 else {})}
        alts = []
        for med in p.get('media', []):
            if statut(espaces(med.get('alt'))):
                constat('photo (texte alternatif)', h)
            a, c = cor.ligne(med.get('alt') or '', h, phase, vide_permis=True)
            if c:
                alts.append({'id': med['id'], 'alt': a})
        if alts:
            m['alts'] = alts
        opts = []
        for o in p.get('options') or []:
            if o['name'] == 'Title':
                continue
            if statut(espaces(o['name'])) or any(statut(espaces(v['name'])) for v in o.get('optionValues') or []):
                constat('option', h)
            n, c = cor.ligne(o['name'], h, phase)
            vals = []
            for v in o.get('optionValues') or []:
                vn, cv = cor.ligne(v['name'], h, phase)
                if cv:
                    vals.append({'id': v['id'], 'name': vn})
            if c or vals:
                opts.append({'id': o['id'], 'name': n if c else None, 'valeurs': vals})
        if opts:
            m['options'] = opts
        mfs = []
        for mf in p.get('metafields', []):
            if mf['namespace'] in MF_IGNORES or mf['type'] not in MF_TEXTE:
                continue
            val = mf.get('value') or ''
            if statut(espaces(val)):
                constat(f"métachamp {mf['namespace']}.{mf['key']}", h)
                v2, c = cor.ligne(val, h, phase)
                if c and v2:
                    mfs.append({'ownerId': pid, 'namespace': mf['namespace'], 'key': mf['key'], 'type': mf['type'], 'value': v2})
        if mfs:
            m['metafields'] = mfs
        if m:
            modifs[pid] = m
    return modifs, constats, exemples


def phrases_inconnues(produits, trad):
    """Toutes les phrases allemandes exactes (hors tableau des motos) sans traduction relue, et tous les mots allemands
    isolés sans traduction relue : ce qu'il faut confier à la traduction automatique."""
    phrases, mots = [], []
    for p in produits.values():
        textes = [p.get('title'), p.get('productType'), (p.get('seo') or {}).get('title'), (p.get('seo') or {}).get('description')]
        textes += [m.get('alt') for m in p.get('media', [])]
        for o in p.get('options') or []:
            textes.append(o['name'])
            textes += [v['name'] for v in o.get('optionValues') or []]
        textes += [mf.get('value') for mf in p.get('metafields', []) if mf['namespace'] not in MF_IGNORES and mf['type'] in MF_TEXTE]
        compat = []
        for s in segments(p.get('descriptionHtml') or ''):
            if s[0] == 'run':
                (compat if s[2] else textes).append(texte_de(s[1]))
        for t in textes:
            t = espaces(t)
            st = statut(t) if t else ''
            if st == 'de':
                _, coeur = separer_puce(t)
                if coeur and trad.cherche(coeur) is None and trad.cherche(t) is None:
                    phrases.append(coeur)
            elif st == 'mixte':
                mots += [w for w in mots_allemands(t)[0] if w.lower() not in trad.mots]
        for t in compat:
            mots += [w for w in mots_allemands(t)[0] if w.lower() not in trad.mots]
    return list(dict.fromkeys(phrases)), list(dict.fromkeys(mots))


def traduire_auto(trad, phrases, mots=()):
    """Traduction automatique des phrases inconnues (les mots isolés ne passent jamais par la traduction automatique)."""
    trad.mt(phrases)
    ecrire_json(os.path.join(SORTIE, 'traductions_auto.json'), trad.auto)


# ------------------------------------------------------------------ écriture
M_PRODUIT = 'mutation($p: ProductUpdateInput!) { productUpdate(product: $p) { userErrors { field message } } }'
M_MEDIA = '''mutation($p: ID!, $m: [UpdateMediaInput!]!) { productUpdateMedia(productId: $p, media: $m) {
             mediaUserErrors { field message } } }'''
M_OPTION = '''mutation($p: ID!, $o: OptionUpdateInput!, $v: [OptionValueUpdateInput!]) {
             productOptionUpdate(productId: $p, option: $o, optionValuesToUpdate: $v) { userErrors { field message } } }'''
M_MF = 'mutation($m: [MetafieldsSetInput!]!) { metafieldsSet(metafields: $m) { userErrors { field message } } }'


def ecrire(shop, modifs):
    compte = Counter()
    debut = time.time()

    def une(item):
        pid, m = item
        err = []
        try:
            entree = {k: v for k, v in m.items() if k in ('title', 'descriptionHtml', 'seo', 'productType')}
            if entree:
                entree['id'] = pid
                err += shop.gql(M_PRODUIT, {'p': entree})['productUpdate']['userErrors']
            if m.get('alts'):
                err += shop.gql(M_MEDIA, {'p': pid, 'm': m['alts']})['productUpdateMedia']['mediaUserErrors']
            for o in m.get('options', []):
                opt = {'id': o['id']}
                if o['name']:
                    opt['name'] = o['name']
                err += shop.gql(M_OPTION, {'p': pid, 'o': opt, 'v': o['valeurs'] or None})['productOptionUpdate']['userErrors']
            if m.get('metafields'):
                err += shop.gql(M_MF, {'m': m['metafields']})['metafieldsSet']['userErrors']
        except Exception as e:
            err.append({'message': str(e)[:300]})
        if err:
            compte['erreur'] += 1
            if compte['erreur'] <= 20:
                log('Erreur', pid, err[:2])
        else:
            compte['ok'] += 1
        n = compte['ok'] + compte['erreur']
        if n % 500 == 0:
            log(f'{n}/{len(modifs)} fiches écrites ({int(time.time() - debut)} s)')

    with ThreadPoolExecutor(4) as ex:
        list(ex.map(une, list(modifs.items())[:MAX_ECRITURES]))
    return compte


def sauvegarder(produits, modifs):
    chemin = os.path.join(SORTIE, f"sauvegarde_avant_{time.strftime('%Y%m%d_%H%M')}.jsonl.gz")
    with gzip.open(chemin, 'wt', encoding='utf-8') as f:
        for pid in modifs:
            p = produits[pid]
            f.write(json.dumps({k: p.get(k) for k in ('id', 'handle', 'title', 'descriptionHtml', 'seo', 'productType', 'media',
                                                      'options', 'metafields')}, ensure_ascii=False) + '\n')
    return chemin


# ------------------------------------------------------------------ passage
def tableau_constats(titre, constats, exemples, total):
    lignes = [f'### {titre}', f'Fiches lues : {total}.']
    if not constats:
        lignes.append('**Aucun texte allemand trouvé.**')
    for champ, n in constats.most_common():
        lignes.append(f"- {champ} : {n} fiche(s) — ex. {', '.join(exemples[champ][:8])}")
    return lignes


def main():
    t0 = time.time()
    shop = Shopify()
    produits = exporter(shop)
    log(f'{len(produits)} fiches exportées ({int(time.time() - t0)} s)')
    marques = {p.get('vendor') for p in produits.values()}
    trad = Traducteur(marques)

    # 1. état des lieux : ce qui est allemand et n'a pas de traduction relue
    cor = Correcteur(trad)
    _, constats, exemples = analyser(produits, cor, 'collecte')
    resume('## Allemand sur les fiches produits', f'Mode : **{MODE}**',
           *tableau_constats('Avant correction', constats, exemples, len(produits)),
           f'Phrases allemandes sans traduction relue : {len(trad.manque)} différentes ; '
           f'mots allemands isolés sans traduction relue : {len(trad.manque_mots)}.')

    # 2. propositions de traduction automatique pour relecture (un exemple réel par phrase-modèle, chaque mot)
    ex_phrases = [trad.exemple[m][0] for m in trad.manque]
    ex_mots = list(trad.manque_mots)
    if TRAD_AUTO and (ex_phrases or ex_mots):
        traduire_auto(trad, ex_phrases, ex_mots)
    ecrire_json(os.path.join(SORTIE, 'a_relire.json'), sorted(
        [{'modele': m, 'exemple': trad.exemple[m][0], 'fiche': trad.exemple[m][1], 'nb': n,
          'auto': trad.auto.get(trad.exemple[m][0], ''), 'auto_ok': Traducteur.valide(trad.exemple[m][0], trad.auto.get(trad.exemple[m][0], ''))}
         for m, n in trad.manque.items()], key=lambda x: -x['nb']))
    ecrire_json(os.path.join(SORTIE, 'a_relire_mots.json'), sorted(
        [{'mot': w, 'nb': n, 'contexte': trad.exemple_mots[w][0], 'fiche': trad.exemple_mots[w][1]}
         for w, n in trad.manque_mots.items()], key=lambda x: -x['nb']))

    if MODE != 'corriger':
        resume('', f'Propositions à relire : allemand/a_relire.json ({len(trad.manque)}) et allemand/a_relire_mots.json ({len(trad.manque_mots)}).',
               "**Rapport seulement : rien n'a été modifié sur le site.**", f'Durée : {int(time.time() - t0)} s.')
        return 0

    # 3. correction : traduction automatique de toutes les phrases et mots encore inconnus, puis écriture
    phrases, mots = phrases_inconnues(produits, trad)
    if TRAD_AUTO and (phrases or mots):
        traduire_auto(trad, phrases, mots)
    cor3 = Correcteur(trad)
    modifs, _, _ = analyser(produits, cor3, 'ecrire')
    resume(f'Fiches à corriger : {len(modifs)}.', *[f'- {k} : {v}' for k, v in cor3.stats.most_common()])
    if modifs:
        chemin = sauvegarder(produits, modifs)
        resume(f"Sauvegarde des textes d'origine : {os.path.basename(chemin)} (pièce jointe du passage, 90 jours).")
        compte = ecrire(shop, modifs)
        resume(f"Écriture : {compte['ok']} fiches corrigées, {compte['erreur']} erreur(s).")

    # 4. contrôle : on relit tout le catalogue, sans aucune table (le moindre mot allemand compte)
    time.sleep(30)
    produits2 = exporter(shop)
    trad2 = Traducteur(marques)
    _, reste, ex2 = analyser(produits2, Correcteur(trad2), 'collecte')
    resume('', *tableau_constats('Contrôle après correction', reste, ex2, len(produits2)), f'Durée : {int(time.time() - t0)} s.')
    ecrire_json(os.path.join(SORTIE, 'controle.json'), {'date': time.strftime('%Y-%m-%d %H:%M'), 'fiches': len(produits2),
                                                       'reste': dict(reste), 'exemples': {k: v for k, v in ex2.items()}})
    return 0 if not reste else 2


if __name__ == '__main__':
    try:
        code = main()
    except Exception as ex:
        import traceback
        traceback.print_exc()
        resume(f'**Erreur** : {ex}')
        code = 1
    sys.exit(code)
