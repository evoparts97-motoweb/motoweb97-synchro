# VERSION 2 du 05/12/2026 (prix d'achat = prix Larsson moins la remise du groupe)
"""Synchro Larsson -> MotoWeb97 (Shopify) : disponibilité + prix, une fois par jour (GitHub Actions).

Source : fichier CSV Larsson mis à jour chaque jour sur leur serveur FTPS (accès fourni par Larsson France).
Colonnes (mail Larsson) : A ID, B ABC (A/B/C = valide, DF = produit arrêté, S = sur commande), C référence,
D titre A, E titre B, F groupe de remise, G prix de vente client HT, H minimum, I stock, J EAN.
Stock (colonne I) : 2 = en stock France, 1 = rupture France mais en stock Allemagne, 0 = rupture France et Allemagne.

Règles (décisions Florent, 24/11 et 30/11/2026) :
- Les fiches Larsson ont le SKU « LAR-<référence> » (référence = colonne C) ; la synchro SIFAM ne les touche pas.
- Stock 2 : vendable, délai normal (champ « livraison.jours_supplementaires » vide).
- Stock 1 : vendable, délai + 2 jours ouvrés (champ « livraison.jours_supplementaires » = 2) — décision 01/12/2026 :
  aucune étiquette France / Allemagne.
- Stock 0, ou article absent du fichier : épuisé (plus de vente).
- DF (produit arrêté) : fiche archivée (retirée du site).
- Prix : la colonne G est le prix de vente HT conseillé par Larsson, PAS le prix d'achat. Le prix d'achat de Florent
  = G x (1 - remise de son groupe, colonne F) ; table des remises tirée de l'import (remises_larsson.json, 05/12/2026).
  Quand G ou le groupe change : nouvel achat = G x (1 - remise du groupe) ; pour les articles « exceptions » (remise
  propre à l'article) : achat suit G dans la même proportion ; groupe inconnu : prix non modifié, signalé.
  Coût de revient = ancien revient + écart d'achat x 1,095 (octroi de mer) ;
  nouveau prix = grille B (comme SIFAM). Fiches « prix-manuel » : prix jamais modifiés.
- Le statut brouillon / actif des fiches n'est jamais changé (sauf DF -> archivé).

Sécurités : fichier de moins de 40 000 lignes -> arrêt sans rien écrire ; baisse de prix de plus de 30 % -> non
appliquée, signalée ; au plus MAX_ECRITURES fiches modifiées par passage (le reste au passage suivant) ;
SIMULATION=1 -> rapport seulement.
"""
import csv
import ftplib
import gzip
import io
import json
import os
import ssl
import sys
import time
import zipfile

from sync_sifam import Shopify, prix_grille_b, f2, log, lire, ecrire, OCTROI, BAISSE_MAX, TAG_MANUEL

PREFIXE = 'LAR-'
MIN_LIGNES = 40000
MAX_ECRITURES = int(os.environ.get('MAX_ECRITURES', '3000'))
SIMULATION = os.environ.get('SIMULATION', '0') == '1'
JOURS_ALLEMAGNE = 2
CODES_STOCK = ('0', '1', '2')
rapport = []


# ------------------------------------------------------------------ fichier Larsson
def telecharger():
    """Télécharge le fichier CSV le plus récent du serveur FTPS Larsson. Renvoie (nom, octets)."""
    hote = os.environ.get('LARSSON_FTP_HOST', 'ftps.larsson-france.fr')
    ftp = ftplib.FTP_TLS(hote, timeout=120, context=ssl.create_default_context())
    ftp.login(os.environ['LARSSON_FTP_USER'], os.environ['LARSSON_FTP_PASSWORD'])
    ftp.prot_p()
    dossier = os.environ.get('LARSSON_FTP_DOSSIER', '')
    if dossier:
        ftp.cwd(dossier)
    nom = os.environ.get('LARSSON_FTP_FICHIER', '')
    if not nom:
        fichiers = []
        try:
            for n, faits in ftp.mlsd(facts=['type', 'modify', 'size']):
                if faits.get('type') == 'file' and n.lower().endswith(('.csv', '.txt', '.zip', '.gz')):
                    fichiers.append((faits.get('modify', ''), n))
        except ftplib.error_perm:
            fichiers = [('', n) for n in ftp.nlst() if n.lower().endswith(('.csv', '.txt', '.zip', '.gz'))]
        if not fichiers:
            raise RuntimeError('aucun fichier CSV trouvé sur le serveur FTP Larsson')
        nom = sorted(fichiers)[-1][1]
        log('Fichiers sur le FTP :', [n for _, n in sorted(fichiers)])
    buf = io.BytesIO()
    ftp.retrbinary('RETR ' + nom, buf.write)
    ftp.quit()
    data = buf.getvalue()
    if nom.lower().endswith('.zip'):
        z = zipfile.ZipFile(io.BytesIO(data))
        nom = [n for n in z.namelist() if n.lower().endswith(('.csv', '.txt'))][0]
        data = z.read(nom)
    elif nom.lower().endswith('.gz'):
        data = gzip.decompress(data)
    return nom, data


def lire_csv(data):
    """Renvoie {référence: dict(abc, prix, stock)}. Accepte ; , ou tabulation, avec ou sans ligne d'en-tête."""
    for enc in ('utf-8-sig', 'cp1252', 'latin-1'):
        try:
            texte = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    premiere = texte.split('\n', 1)[0]
    sep = max(['\t', ';', ','], key=premiere.count)
    lignes = list(csv.reader(io.StringIO(texte), delimiter=sep))
    entete = [c.strip().lower() for c in lignes[0]]
    noms = {'ref': ('jjmnr', 'referenz', 'reference', 'référence', 'ref'), 'abc': ('abc',),
            'prix': ('price_final', 'prix', 'preis', 'vk'), 'stock': ('fr_stock', 'stock', 'bestand'),
            'groupe': ('agr', 'groupe', 'rabattgruppe')}
    pos = {}
    for k, alias in noms.items():
        for i, c in enumerate(entete):
            if c in alias:
                pos[k] = i
                break
    if len(pos) >= 4 and all(k in pos for k in ('ref', 'abc', 'prix', 'stock')):
        lignes = lignes[1:]
        pos.setdefault('groupe', 5)
    else:                                            # pas d'en-tête reconnu : positions du mail Larsson (C, B, F, G, I)
        pos = {'ref': 2, 'abc': 1, 'prix': 6, 'stock': 8, 'groupe': 5}
        if not any(ch.isdigit() for ch in (lignes[0][pos['stock']] if len(lignes[0]) > 8 else '')):
            lignes = lignes[1:]
    out = {}
    for l in lignes:
        if len(l) <= max(pos.values()):
            continue
        ref = l[pos['ref']].strip().replace('.', '')
        if not ref:
            continue
        out[ref] = dict(abc=l[pos['abc']].strip().upper(), prix=f2(l[pos['prix']]), stock=l[pos['stock']].strip() or '0',
                        groupe=l[pos['groupe']].strip())
    return out


# ------------------------------------------------------------------ Shopify
def catalogue(shop):
    """Toutes les variantes LAR-* (opération groupée)."""
    q = '''{ productVariants(query: "sku:%s*") { edges { node {
          id sku price inventoryPolicy
          product { id tags status achat: metafield(namespace: "tarif", key: "prix_achat_ht") { value }
                    jours: metafield(namespace: "livraison", key: "jours_supplementaires") { value } }
          inventoryItem { id unitCost { amount } } } } } }''' % PREFIXE
    r = shop.gql('mutation($q: String!) { bulkOperationRunQuery(query: $q) { bulkOperation { id } userErrors { message } } }', {'q': q})
    if r['bulkOperationRunQuery']['userErrors']:
        raise RuntimeError(r['bulkOperationRunQuery']['userErrors'])
    op_id = r['bulkOperationRunQuery']['bulkOperation']['id']
    while True:
        time.sleep(5)
        op = shop.gql('query($id: ID!) { node(id: $id) { ... on BulkOperation { status errorCode url } } }', {'id': op_id})['node']
        if op['status'] in ('COMPLETED', 'FAILED', 'CANCELED', 'EXPIRED'):
            break
    if op['status'] != 'COMPLETED':
        raise RuntimeError(f"lecture du catalogue Shopify en échec : {op['status']} {op.get('errorCode')}")
    out = {}
    if not op.get('url'):
        return out
    import urllib.request
    with urllib.request.urlopen(op['url'], timeout=600) as r:
        for ligne in r:
            n = json.loads(ligne)
            sku = (n.get('sku') or '').strip()
            if not sku.startswith(PREFIXE):
                continue
            p = n['product']
            cout = (n.get('inventoryItem') or {}).get('unitCost') or {}
            out[sku] = dict(id=n['id'], produit=p['id'], tags=p.get('tags') or [], statut=p.get('status') or '',
                            prix=f2(n.get('price')), politique=n.get('inventoryPolicy'), item=n['inventoryItem']['id'],
                            cout=f2(cout['amount']) if cout.get('amount') else None,
                            achat=f2((p.get('achat') or {}).get('value')) if p.get('achat') else None,
                            jours=int(f2((p.get('jours') or {}).get('value'))) if p.get('jours') else 0)
    return out


def ecrire_dispo(shop, par_produit):
    """par_produit = {produit: [(variante, politique)]} : CONTINUE = vendable, DENY = épuisé (stock 0)."""
    m = '''mutation($p: ID!, $v: [ProductVariantsBulkInput!]!) { productVariantsBulkUpdate(productId: $p, variants: $v) {
             userErrors { field message } } }'''
    err = 0
    for pid, vs in par_produit.items():
        ue = shop.gql(m, {'p': pid, 'v': [{'id': v, 'inventoryPolicy': pol} for v, pol in vs]})['productVariantsBulkUpdate']['userErrors']
        if ue:
            err += 1
            log('Erreur disponibilité', pid, ue[:2])
    return err


def ecrire_delais(shop, delais):
    """delais = {produit: jours} ; 0 = délai normal (champ supprimé)."""
    err = 0
    pose = [{'ownerId': pid, 'namespace': 'livraison', 'key': 'jours_supplementaires', 'type': 'number_integer', 'value': str(j)}
            for pid, j in delais.items() if j]
    for i in range(0, len(pose), 25):
        ue = shop.gql('mutation($m: [MetafieldsSetInput!]!) { metafieldsSet(metafields: $m) { userErrors { message } } }',
                      {'m': pose[i:i + 25]})['metafieldsSet']['userErrors']
        err += bool(ue)
    retire = [{'ownerId': pid, 'namespace': 'livraison', 'key': 'jours_supplementaires'} for pid, j in delais.items() if not j]
    for i in range(0, len(retire), 25):
        ue = shop.gql('mutation($m: [MetafieldIdentifierInput!]!) { metafieldsDelete(metafields: $m) { userErrors { message } } }',
                      {'m': retire[i:i + 25]})['metafieldsDelete']['userErrors']
        err += bool(ue)
    return err


def archiver(shop, produits):
    err = 0
    for pid in produits:
        ue = shop.gql('mutation($p: ProductUpdateInput!) { productUpdate(product: $p) { userErrors { message } } }',
                      {'p': {'id': pid, 'status': 'ARCHIVED'}})['productUpdate']['userErrors']
        err += bool(ue)
    return err


# ------------------------------------------------------------------ passage
def passage():
    t0 = time.time()
    nom, data = telecharger()
    lar = lire_csv(data)
    log('Fichier Larsson :', nom, '—', len(lar), 'articles')
    if len(lar) < MIN_LIGNES:
        rapport.append(f"**Arrêt de sécurité** : le fichier Larsson « {nom} » ne contient que {len(lar)} articles. Rien n'a été modifié.")
        return 1
    shop = Shopify()
    cat = catalogue(shop)
    log('Shopify :', len(cat), 'variantes Larsson')
    etat = lire('etat_larsson.json', {})            # sku -> {g: prix Larsson HT de référence, a: achat de référence, f: groupe}
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'remises_larsson.json'), encoding='utf-8') as fr:
        tab = json.load(fr)
    REMISES, EXCEPTIONS = tab['remises'], set(tab['exceptions'])
    REM_ARTICLE = tab.get('remises_article', {})      # remise propre à un article, vérifiée par Florent
    BAISSES_OK = set(tab.get('baisses_validees', []))  # baisses > 30 % validées par Florent
    inconnus = []

    dispo, delais, a_archiver, prix_par_produit, baisses = {}, {}, [], {}, []
    compte = dict(france=0, allemagne=0, epuise=0, absent=0, df=0, prix=0)
    touches = 0
    for sku, v in cat.items():
        if v['statut'] == 'ARCHIVED':
            continue
        if touches >= MAX_ECRITURES:
            break
        l = lar.get(sku[len(PREFIXE):])
        modif = False
        if l and l['abc'] == 'DF':
            a_archiver.append(v['produit'])
            compte['df'] += 1
            rapport.append(f'- {sku} : produit arrêté chez Larsson (DF) -> fiche archivée')
            touches += 1
            continue
        code = l['stock'] if (l and l['stock'] in CODES_STOCK) else '0'
        if l is None:
            compte['absent'] += 1
        compte[{'2': 'france', '1': 'allemagne', '0': 'epuise'}[code]] += 1
        # ---- disponibilité
        politique = 'DENY' if code == '0' else 'CONTINUE'
        if v['politique'] != politique:
            dispo.setdefault(v['produit'], []).append((v['id'], politique))
            modif = True
        jours = JOURS_ALLEMAGNE if code == '1' else 0
        if code != '0' and v['jours'] != jours:
            delais[v['produit']] = jours
            modif = True
        # ---- prix
        e = etat.get(sku)
        if l and l['prix'] > 0:
            ref = sku[len(PREFIXE):]
            if e is None:
                etat[sku] = e = {'g': l['prix'], 'a': v['achat'], 'f': l['groupe']}
            elif 'f' not in e and abs(l['prix'] - e['g']) < 0.005:
                e['f'] = l['groupe']
            chg_prix = abs(l['prix'] - e['g']) >= 0.005
            chg_grp = 'f' in e and e['f'] != l['groupe']
            if (chg_prix or chg_grp) and TAG_MANUEL not in v['tags'] and v['cout'] and e.get('a'):
                if ref in REM_ARTICLE:
                    achat = round(l['prix'] * (1 - REM_ARTICLE[ref]), 2)
                elif ref in EXCEPTIONS:
                    achat = round(e['a'] * l['prix'] / e['g'], 2)
                elif l['groupe'] in REMISES:
                    achat = round(l['prix'] * (1 - REMISES[l['groupe']]), 2)
                else:
                    achat = None
                    inconnus.append(f"- {sku} : groupe de remise {l['groupe']} inconnu (prix Larsson {e['g']:.2f} -> {l['prix']:.2f} HT) — prix non modifié")
                if achat is not None:
                    revient = round(v['cout'] + (achat - e['a']) * (1 + OCTROI), 2)
                    prix = prix_grille_b(revient)
                    detail = f"achat {e['a']:.2f} -> {achat:.2f} HT, prix Larsson {e['g']:.2f} -> {l['prix']:.2f} HT, groupe {e.get('f', '?')} -> {l['groupe']}"
                    if prix < v['prix'] * (1 - BAISSE_MAX) and ref not in BAISSES_OK:
                        baisses.append(f"{sku} : {v['prix']:.2f} -> {prix:.2f} € ({detail}) — NON appliqué, à vérifier")
                    elif abs(prix - v['prix']) >= 0.005:
                        prix_par_produit.setdefault(v['produit'], []).append(dict(id=v['id'], prix=prix, revient=revient, sku=sku, achat=achat, g=l['prix'], f=l['groupe']))
                        rapport.append(f"- {sku} : {v['prix']:.2f} -> {prix:.2f} € ({detail})")
                        compte['prix'] += 1
                        modif = True
                    else:
                        etat[sku] = {'g': l['prix'], 'a': achat, 'f': l['groupe']}
        touches += modif

    log('Écritures : disponibilité', sum(len(x) for x in dispo.values()), '— délais', len(delais), '— prix', compte['prix'],
        '— archivages', len(a_archiver))
    err = 0
    if SIMULATION:
        rapport.insert(0, "**Simulation** : rien n'a été écrit.")
    else:
        err += ecrire_dispo(shop, dispo)
        err += ecrire_delais(shop, delais)
        err += archiver(shop, a_archiver)
        if prix_par_produit:
            err += shop.ecrire_prix(prix_par_produit)
        if err == 0:
            for vs in prix_par_produit.values():
                for x in vs:
                    etat[x['sku']] = {'g': x['g'], 'a': x['achat'], 'f': x['f']}
            ecrire('etat_larsson.json', etat)

    entete = ['## Synchro Larsson',
              f"Fichier « {nom} » : {len(lar)} articles. Site : {len(cat)} variantes Larsson.",
              f"Stock France : {compte['france']} — stock Allemagne : {compte['allemagne']} — épuisés : {compte['epuise']} "
              f"(dont {compte['absent']} absents du fichier) — produits arrêtés archivés : {compte['df']}.",
              f"{compte['prix']} prix modifiés, {err} erreur(s), {round(time.time() - t0)} s."]
    if touches >= MAX_ECRITURES:
        entete.append(f'Limite de {MAX_ECRITURES} fiches modifiées atteinte : la suite au prochain passage.')
    if inconnus:
        entete.append(f'\n### {len(inconnus)} article(s) dont le groupe de remise est inconnu (prix non modifié)')
        entete += inconnus[:100]
    if baisses:
        entete.append(f'\n### {len(baisses)} baisse(s) de prix de plus de {int(BAISSE_MAX * 100)} % bloquée(s)')
        entete += [f'- {b}' for b in baisses[:200]]
    if compte['prix'] or compte['df']:
        entete.append('\n### Modifications')
    rapport[:0] = entete
    return 1 if err else 0


if __name__ == '__main__':
    try:
        code = passage()
    except Exception as ex:
        rapport.append(f'**Erreur** : {ex}')
        code = 1
    texte = '\n'.join(rapport[:600])
    print(texte)
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as f:
            f.write(texte + '\n')
    sys.exit(code)
