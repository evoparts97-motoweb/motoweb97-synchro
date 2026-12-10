# VERSION 1 du 10/12/2026 (aucune trace d'allemand sur les fiches produits MotoWeb97)
"""Cherche l'allemand sur TOUTES les fiches produits (SIFAM, Larsson, autres) et le remplace par du français.

Champs contrôlés : titre, description (y compris le tableau des motos compatibles), titre et description SEO,
textes alternatifs des photos, noms et valeurs d'options, type de produit, métachamps texte affichés.

Pour chaque ligne en allemand, dans l'ordre :
  1. table de traductions relues (traductions_allemand.json, même dossier) — phrase exacte, puis « modèle »
     où les nombres sont remplacés par {0}, {1}… (« Maße: 25 x 52 mm » et « Maße: 17 x 47 mm » = une seule entrée) ;
  2. traductions automatiques déjà faites (allemand/traductions_auto.json, gardées d'un passage à l'autre) ;
  3. traduction automatique allemand -> français (modèle Helsinki-NLP/opus-mt-de-fr, sur la machine GitHub),
     acceptée seulement si le résultat n'est plus de l'allemand, garde les mêmes nombres et a une longueur normale ;
  4. sinon la ligne est RETIRÉE de la description (jamais d'allemand laissé en ligne).
Tableau des motos compatibles : mots allemands remplacés un par un (Automatik -> automatique…), noms de modèles
(Simson Schwalbe…) jamais touchés, aucun modèle retiré.

Modes (variable MODE) :
  rapport  : rien n'est écrit sur le site ; liste des textes allemands + propositions de traduction automatique
             dans allemand/ (déposé dans le dépôt pour relecture) ;
  corriger : écrit les fiches corrigées (sauvegarde de l'ancien texte en pièce jointe du passage), puis relit tout
             le catalogue et compte ce qui reste (doit être 0).
Variables : SHOPIFY_SHOP, SHOPIFY_CLIENT_ID, SHOPIFY_CLIENT_SECRET, MODE, TRADUCTION_AUTO (1 = autorisée, défaut 1),
            MAX_ECRITURES (défaut 20000).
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
from detecteur_allemand import est_allemand, mots_allemands, MODELES   # noqa: E402
from sync_sifam import Shopify, log                                    # noqa: E402

MODE = os.environ.get('MODE', 'rapport')
TRAD_AUTO = os.environ.get('TRADUCTION_AUTO', '1') == '1'
MAX_ECRITURES = int(os.environ.get('MAX_ECRITURES', '20000'))
SORTIE = os.environ.get('DOSSIER_SORTIE', 'allemand')
os.makedirs(SORTIE, exist_ok=True)

NOMBRE = re.compile(r'\d+(?:[.,]\d+)?')
PUCE = re.compile(r'^([\s\-–·•*>]+)')
BLOCS = {'p', 'div', 'li', 'ul', 'ol', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'td', 'th', 'tr', 'table', 'tbody', 'thead',
         'summary', 'details', 'dd', 'dt', 'dl', 'br', 'hr', 'section', 'blockquote', 'figcaption', 'img'}
ETIQUETTES_SEULES = re.compile(r'^(attention|remarque|note|important|avertissement|conseil|info|remarques|nota|à noter)\s*:?\s*$', re.I)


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


def ecrire_json(chemin, data, gz=False):
    if gz:
        with gzip.open(chemin, 'wt', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=0, sort_keys=True)
    else:
        with open(chemin, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=1, sort_keys=True)


def espaces(t):
    return re.sub(r'\s+', ' ', t.replace('\xa0', ' ')).strip()


def modele_de(t):
    """« Maße: 25 x 52 mm » -> (« Maße: {0} x {1} mm », ['25', '52'])."""
    nums = []

    def rep(m):
        nums.append(m.group(0))
        return '{%d}' % (len(nums) - 1)
    return NOMBRE.sub(rep, t), nums


# ------------------------------------------------------------------ traductions
class Traducteur:
    def __init__(self):
        table = lire_json(os.path.join(ICI, 'traductions_allemand.json'), {})
        self.exact = dict(table.get('traductions', {}))
        try:      # première table (05/12/2026)
            with gzip.open(os.path.join(ICI, 'traductions_larsson.json.gz'), 'rt', encoding='utf-8') as f:
                for de, fr in json.load(f)['traductions'].items():
                    self.exact.setdefault(espaces(de), fr)
        except FileNotFoundError:
            pass
        self.modeles = {}
        for de, fr in table.get('modeles', {}).items():
            if set(re.findall(r'\{\d+\}', de)) == set(re.findall(r'\{\d+\}', fr)):
                self.modeles[de] = fr
        self.retirer = set(table.get('a_retirer', []))
        self.motos = {k.lower(): v for k, v in table.get('motos', {}).items()}       # mot allemand -> français
        self.modeles_motos = {m.lower() for m in table.get('noms_de_modeles', [])} | MODELES
        self.auto = lire_json(os.path.join(SORTIE, 'traductions_auto.json'), {})     # cache des traductions automatiques
        self.manque = Counter()            # textes allemands sans traduction relue
        self.exemple = {}
        self.manque_motos = Counter()
        self.exemple_motos = {}
        self._mt = None

    # -- phrases
    def cherche(self, texte):
        """Traduction relue (ou None). texte sans puce."""
        if texte in self.retirer:
            return ''
        if texte in self.exact:
            return self.exact[texte]
        m, nums = modele_de(texte)
        if m in self.modeles:
            try:
                return self.modeles[m].format(*nums)
            except (IndexError, KeyError, ValueError):
                return None
        if m in self.retirer:
            return ''
        return None

    def note_manque(self, texte, handle):
        m, _ = modele_de(texte)
        self.manque[m] += 1
        self.exemple.setdefault(m, (texte, handle))

    def mt(self, textes):
        """Traduction automatique d'une liste de textes (sans doublons). Renvoie {texte: traduction validée ou ''}."""
        a_faire = [t for t in dict.fromkeys(textes) if t not in self.auto]
        if a_faire and TRAD_AUTO:
            try:
                self._mt_lots(a_faire)
            except Exception as e:           # la traduction automatique n'est qu'une aide : on continue sans
                log('Traduction automatique indisponible :', str(e)[:300])
            ecrire_json(os.path.join(SORTIE, 'traductions_auto.json'), self.auto)
        return {t: self.auto.get(t, '') for t in textes}

    def _mt_lots(self, a_faire):
        if True:
            if self._mt is None:
                log('Chargement du modèle de traduction automatique…')
                from transformers import MarianMTModel, MarianTokenizer
                import torch
                torch.set_num_threads(os.cpu_count() or 4)
                nom = 'Helsinki-NLP/opus-mt-de-fr'
                self._mt = (MarianTokenizer.from_pretrained(nom), MarianMTModel.from_pretrained(nom).eval(), torch)
            tok, mod, torch = self._mt
            debut = time.time()
            a_faire.sort(key=len)
            for i in range(0, len(a_faire), 32):
                lot = a_faire[i:i + 32]
                with torch.no_grad():
                    enc = tok(lot, return_tensors='pt', padding=True, truncation=True, max_length=400)
                    out = mod.generate(**enc, num_beams=4, max_new_tokens=512)
                for src, o in zip(lot, tok.batch_decode(out, skip_special_tokens=True)):
                    self.auto[src] = o.strip()
                if (i // 32) % 50 == 0:
                    log(f'traduction automatique : {i + len(lot)}/{len(a_faire)} ({int(time.time() - debut)} s)')
                if (i // 32) % 200 == 199:
                    ecrire_json(os.path.join(SORTIE, 'traductions_auto.json'), self.auto)

    @staticmethod
    def valide(src, fr):
        """Traduction automatique acceptable ?"""
        if not fr or est_allemand(fr):
            return False
        if not (0.35 <= len(fr) / max(len(src), 1) <= 3.0):
            return False
        if Counter(NOMBRE.findall(src.replace(',', '.'))) - Counter(NOMBRE.findall(fr.replace(',', '.'))):
            return False                                   # un nombre (cote, référence) a disparu ou changé
        if re.search(r'(\b\w+\b)(\s+\1\b){3,}', fr):      # répétition anormale
            return False
        return True

    # -- motos (tableau de compatibilité)
    def mot_moto(self, mot):
        return self.motos.get(mot.lower())


# ------------------------------------------------------------------ découpage du HTML
JETON = re.compile(r'(<[^>]+>)')


def nom_balise(tag):
    m = re.match(r'</?\s*([a-zA-Z0-9]+)', tag)
    return m.group(1).lower() if m else ''


def segments(html_txt):
    """Découpe la description en morceaux : ('tag', texte) ou ('run', [pièces], dans_compat).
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
                if nb == 'details' and 'mw-compat' in piece and not piece.startswith('</'):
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


def run_allemand(run, compat, modeles_motos):
    """Le morceau contient-il de l'allemand ? Tableau des motos : le moindre mot allemand (hors noms de modèles)."""
    txt = texte_de(run)
    if not txt:
        return False
    if compat:
        return any(w.lower() not in modeles_motos for w in mots_allemands(txt)[0])
    return est_allemand(txt)


# ------------------------------------------------------------------ correction d'un texte
class Correcteur:
    def __init__(self, trad):
        self.t = trad
        self.stats = Counter()

    def phrase(self, texte, handle, phase):
        """phase 'collecte' : note ce qui manque ; phase 'ecrire' : renvoie la traduction (ou '' = retirer)."""
        m = PUCE.match(texte)
        puce = m.group(1) if m else ''
        coeur = texte[len(puce):].strip()
        if not coeur:
            return texte
        fr = self.t.cherche(coeur)
        if fr is None:
            fr = self.t.cherche(texte)
        if fr is not None:
            self.stats['table'] += 1
            return (puce + fr) if fr else ''
        if phase == 'collecte':
            self.t.note_manque(coeur, handle)
            return None
        auto = self.t.auto.get(coeur)
        if auto and Traducteur.valide(coeur, auto):
            self.stats['auto'] += 1
            return puce + auto
        self.stats['retire'] += 1
        return ''

    def motos(self, texte, handle, phase):
        """Remplace les mots allemands d'un texte du tableau de compatibilité. Renvoie le texte corrigé."""
        nouveau = texte
        de, _ = mots_allemands(texte)
        for mot in dict.fromkeys(de):
            if mot.lower() in self.t.modeles_motos:
                continue
            fr = self.t.mot_moto(mot)
            if fr is None and phase == 'ecrire':
                a = self.t.auto.get('moto:' + mot)
                if a and not est_allemand(a) and len(a) <= 3 * len(mot) + 10:
                    fr = a
            if fr is None:
                if phase == 'collecte':
                    self.t.manque_motos[mot] += 1
                    self.t.exemple_motos.setdefault(mot, (texte[:160], handle))
                continue
            nouveau = re.sub(r'(?<![\wÀ-ÿ])' + re.escape(mot) + r'(?![\wÀ-ÿ])', fr, nouveau)
        return nouveau

    def description(self, body, handle, phase):
        segs = segments(body)
        sortie, change = [], False
        for s in segs:
            if s[0] == 'tag':
                sortie.append(s[1])
                continue
            _, run, compat = s
            txt = texte_de(run)
            if not run_allemand(run, compat, self.t.modeles_motos):
                sortie.append(''.join(run))
                continue
            change = True
            if compat:     # tableau des motos : mot à mot, pièce par pièce (on garde les <span data-m>)
                pieces = [p if p.startswith('<') else html.escape(self.motos(html.unescape(p), handle, phase), quote=False)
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
            nouveau = re.sub(r'<(p|li|h[1-6]|div|dd|dt)\b[^>]*>(\s|<br\s*/?>|&nbsp;)*</\1>', '', nouveau)
            nouveau = re.sub(r'<(ul|ol|dl)\b[^>]*>\s*</\1>', '', nouveau)
        nouveau = re.sub(r'<p>\s*(?:' + ETIQUETTES_SEULES.pattern[1:-1] + r')\s*</p>(?=\s*(<h[1-6]|$))', '', nouveau, flags=re.I)
        return nouveau, nouveau != body

    def ligne(self, texte, handle, phase, peut_retirer=False):
        """Titre, SEO, alt, option… : traduit si allemand. Renvoie (nouveau, changé)."""
        if not texte or not est_allemand(espaces(texte)):
            return texte, False
        fr = self.phrase(espaces(texte), handle, phase)
        if fr is None:
            return texte, False
        if fr == '' and not peut_retirer:
            return texte, False          # titre : jamais vidé (signalé dans le rapport)
        return fr, True


# ------------------------------------------------------------------ catalogue
def exporter(shop):
    q = '''{ products { edges { node {
          id handle title status productType descriptionHtml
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


MF_TEXTE = ('single_line_text_field', 'multi_line_text_field', 'rich_text_field')
MF_IGNORES = ('tarif', 'global')        # tarif = interne, jamais affiché ; global = SEO (contrôlé à part)


def analyser(produits, cor, phase):
    """Renvoie {pid: modifications} et la liste des constats (texte allemand trouvé)."""
    modifs, constats = {}, Counter()
    exemples = defaultdict(list)
    for pid, p in produits.items():
        h = p['handle']
        m = {}
        t, c = cor.ligne(p.get('title') or '', h, phase)
        if est_allemand(espaces(p.get('title') or '')):
            constats['titre'] += 1
            exemples['titre'].append(h)
        if c:
            m['title'] = t
        body = p.get('descriptionHtml') or ''
        nb, c = cor.description(body, h, phase)
        if c or (phase == 'collecte' and any(s[0] == 'run' and run_allemand(s[1], s[2], cor.t.modeles_motos) for s in segments(body))):
            constats['description'] += 1
            exemples['description'].append(h)
        if c:
            m['descriptionHtml'] = nb
        seo = p.get('seo') or {}
        st, c1 = cor.ligne(seo.get('title') or '', h, phase)
        sd, c2 = cor.ligne(seo.get('description') or '', h, phase, peut_retirer=True)
        if est_allemand(espaces(seo.get('title') or '')) or est_allemand(espaces(seo.get('description') or '')):
            constats['seo'] += 1
            exemples['seo'].append(h)
        if c1 or c2:
            m['seo'] = {**({'title': st} if c1 else {}), **({'description': sd} if c2 else {})}
        pt, c = cor.ligne(p.get('productType') or '', h, phase)
        if est_allemand(espaces(p.get('productType') or '')):
            constats['type de produit'] += 1
            exemples['type de produit'].append(h)
        if c:
            m['productType'] = pt
        alts = []
        for med in p.get('media', []):
            a, c = cor.ligne(med.get('alt') or '', h, phase, peut_retirer=True)
            if est_allemand(espaces(med.get('alt') or '')):
                constats['photo (texte alternatif)'] += 1
                exemples['photo (texte alternatif)'].append(h)
            if c:
                alts.append({'id': med['id'], 'alt': a})
        if alts:
            m['alts'] = alts
        opts = []
        for o in p.get('options') or []:
            if o['name'] == 'Title':
                continue
            n, c = cor.ligne(o['name'], h, phase)
            vals = []
            for v in o.get('optionValues') or []:
                vn, cv = cor.ligne(v['name'], h, phase)
                if est_allemand(espaces(v['name'])):
                    constats['option'] += 1
                    exemples['option'].append(h)
                if cv:
                    vals.append({'id': v['id'], 'name': vn})
            if est_allemand(espaces(o['name'])):
                constats['option'] += 1
                exemples['option'].append(h)
            if c or vals:
                opts.append({'id': o['id'], 'name': n if c else None, 'valeurs': vals})
        if opts:
            m['options'] = opts
        mfs = []
        for mf in p.get('metafields', []):
            if mf['namespace'] in MF_IGNORES or mf['type'] not in MF_TEXTE:
                continue
            val = mf.get('value') or ''
            if mf['type'] == 'rich_text_field':
                continue          # aucun en service sur la boutique ; signalé seulement
            if est_allemand(espaces(val)):
                constats[f"métachamp {mf['namespace']}.{mf['key']}"] += 1
                exemples[f"métachamp {mf['namespace']}.{mf['key']}"].append(h)
                if mf['type'] == 'single_line_text_field':
                    v2, c = cor.ligne(val, h, phase, peut_retirer=False)
                    if c:
                        mfs.append({'ownerId': pid, 'namespace': mf['namespace'], 'key': mf['key'], 'type': mf['type'], 'value': v2})
        if mfs:
            m['metafields'] = mfs
        if m:
            modifs[pid] = m
    return modifs, constats, exemples


# ------------------------------------------------------------------ écriture
M_PRODUIT = 'mutation($p: ProductUpdateInput!) { productUpdate(product: $p) { userErrors { field message } } }'
M_MEDIA = '''mutation($p: ID!, $m: [UpdateMediaInput!]!) { productUpdateMedia(productId: $p, media: $m) {
             mediaUserErrors { field message } } }'''
M_OPTION = '''mutation($p: ID!, $o: OptionUpdateInput!, $v: [OptionValueUpdateInput!]) {
             productOptionUpdate(productId: $p, option: $o, optionValuesToUpdate: $v) { userErrors { field message } } }'''
M_MF = 'mutation($m: [MetafieldsSetInput!]!) { metafieldsSet(metafields: $m) { userErrors { field message } } }'


def ecrire(shop, modifs):
    compte = Counter()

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
            log(f'{n}/{len(modifs)} fiches écrites')

    with ThreadPoolExecutor(4) as ex:
        list(ex.map(une, list(modifs.items())[:MAX_ECRITURES]))
    return compte


def sauvegarder(produits, modifs):
    chemin = os.path.join(SORTIE, f"sauvegarde_avant_{time.strftime('%Y%m%d_%H%M')}.jsonl.gz")
    with gzip.open(chemin, 'wt', encoding='utf-8') as f:
        for pid in modifs:
            p = produits[pid]
            f.write(json.dumps({k: p.get(k) for k in ('id', 'handle', 'title', 'descriptionHtml', 'seo', 'productType', 'media', 'options')},
                               ensure_ascii=False) + '\n')
    return chemin


# ------------------------------------------------------------------ passage
def tableau_constats(titre, constats, exemples, total):
    lignes = [f'### {titre}', f'Fiches lues : {total}.']
    if not constats:
        lignes.append('**Aucun texte allemand trouvé.**')
    for champ, n in constats.most_common():
        ex = ', '.join(dict.fromkeys(exemples[champ]))
        lignes.append(f'- {champ} : {n} — ex. {ex[:300]}')
    return lignes


def main():
    t0 = time.time()
    shop = Shopify()
    produits = exporter(shop)
    log(f'{len(produits)} fiches exportées ({int(time.time() - t0)} s)')
    trad = Traducteur()
    cor = Correcteur(trad)

    # 1. collecte : ce qui est allemand et n'a pas de traduction relue
    _, constats, exemples = analyser(produits, cor, 'collecte')
    resume('## Allemand sur les fiches produits', f"Mode : **{MODE}**", *tableau_constats('Avant correction', constats, exemples, len(produits)),
           f'Textes allemands sans traduction relue : {len(trad.manque)} différents ; mots allemands dans les tableaux de motos : {len(trad.manque_motos)}.')

    # 2. propositions de traduction automatique (pour relecture) : un exemple réel par modèle + mots des tableaux motos
    textes = list(trad.manque)
    mots = list(trad.manque_motos)
    if TRAD_AUTO and (textes or mots):
        trad.mt([trad.exemple[m][0] for m in textes] + mots)
        for m in mots:
            trad.auto['moto:' + m] = trad.auto.get(m, '')
        ecrire_json(os.path.join(SORTIE, 'traductions_auto.json'), trad.auto)
    a_relire = []
    for m in textes:
        src, handle = trad.exemple[m]
        a_relire.append({'modele': m, 'exemple': src, 'fiche': handle, 'nb': trad.manque[m],
                         'auto': trad.auto.get(src, ''), 'auto_ok': Traducteur.valide(src, trad.auto.get(src, ''))})
    a_relire.sort(key=lambda x: -x['nb'])
    ecrire_json(os.path.join(SORTIE, 'a_relire.json'), a_relire)
    ecrire_json(os.path.join(SORTIE, 'a_relire_motos.json'),
                sorted([{'mot': m, 'nb': n, 'exemple': trad.exemple_motos[m][0], 'fiche': trad.exemple_motos[m][1],
                         'auto': trad.auto.get('moto:' + m, '')} for m, n in trad.manque_motos.items()], key=lambda x: -x['nb']))

    if MODE != 'corriger':
        resume('', f'Propositions à relire : allemand/a_relire.json ({len(a_relire)}) et allemand/a_relire_motos.json ({len(mots)}).',
               "**Rapport seulement : rien n'a été modifié sur le site.**", f'Durée : {int(time.time() - t0)} s.')
        return 0

    # 3. correction : traduction automatique de toutes les phrases exactes sans traduction relue, puis écriture
    exactes = collecter_exactes(produits, trad)
    if TRAD_AUTO and exactes:
        trad.mt(exactes)
    cor3 = Correcteur(trad)
    modifs, _, _ = analyser(produits, cor3, 'ecrire')
    resume(f'Fiches à corriger : {len(modifs)} — lignes : {cor3.stats["table"]} traduites (table relue), '
           f'{cor3.stats["auto"]} traduites automatiquement, {cor3.stats["retire"]} retirées (pas de traduction sûre).')
    if modifs:
        chemin = sauvegarder(produits, modifs)
        resume(f'Sauvegarde des textes d\'origine : {chemin} (pièce jointe du passage).')
        compte = ecrire(shop, modifs)
        resume(f"Écriture : {compte['ok']} fiches corrigées, {compte['erreur']} erreur(s).")

    # 4. contrôle : on relit tout le catalogue
    time.sleep(30)
    produits2 = exporter(shop)
    trad_vide = Traducteur()
    _, reste, ex2 = analyser(produits2, Correcteur(trad_vide), 'collecte')
    resume('', *tableau_constats('Contrôle après correction', reste, ex2, len(produits2)), f'Durée : {int(time.time() - t0)} s.')
    ecrire_json(os.path.join(SORTIE, 'controle.json'), {'date': time.strftime('%Y-%m-%d %H:%M'), 'fiches': len(produits2),
                                                       'reste': dict(reste), 'exemples': {k: v[:50] for k, v in ex2.items()}})
    return 0 if not reste else 2


def collecter_exactes(produits, trad):
    """Toutes les phrases allemandes exactes (hors tableau des motos) qui n'ont pas de traduction relue."""
    out = []
    for p in produits.values():
        textes = [p.get('title') or '', (p.get('seo') or {}).get('title') or '', (p.get('seo') or {}).get('description') or '',
                  p.get('productType') or ''] + [m.get('alt') or '' for m in p.get('media', [])]
        for o in p.get('options') or []:
            textes.append(o['name'])
            textes += [v['name'] for v in o.get('optionValues') or []]
        for mf in p.get('metafields', []):
            if mf['namespace'] not in MF_IGNORES and mf['type'] == 'single_line_text_field':
                textes.append(mf.get('value') or '')
        for s in segments(p.get('descriptionHtml') or ''):
            if s[0] == 'run' and not s[2]:
                textes.append(texte_de(s[1]))
        for t in textes:
            t = espaces(t)
            if not t or not est_allemand(t):
                continue
            m = PUCE.match(t)
            coeur = t[len(m.group(1)):].strip() if m else t
            if coeur and trad.cherche(coeur) is None and trad.cherche(t) is None:
                out.append(coeur)
    return list(dict.fromkeys(out))


if __name__ == '__main__':
    try:
        code = main()
    except Exception as ex:
        import traceback
        traceback.print_exc()
        resume(f'**Erreur** : {ex}')
        code = 1
    sys.exit(code)
