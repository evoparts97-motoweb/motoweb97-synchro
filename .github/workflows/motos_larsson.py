# VERSION 3 du 04/12/2026 (écriture fiche par fiche si l'opération groupée est refusée ; reprise possible)
"""Branche les fiches Larsson (SKU LAR-*) sur le sélecteur de motos MotoWeb97.

Pour chaque fiche Larsson présente sur Shopify :
  - ajoute les étiquettes moto-<id> des motos du sélecteur reconnues avec certitude
    (rapprochement Larsson -> sélecteur fait à part, fichier motos_larsson.json.gz) ;
  - écrit le métachamp moto.ids (« id:années;… ») utilisé par la pastille « Compatible avec votre moto » ;
  - au-delà de 250 étiquettes (limite Shopify), range le surplus dans la liste complémentaire
    du magasin (shop.metafields.moto.extra), comme pour SIFAM.

Ne retire jamais rien : les étiquettes existantes sont conservées, on ne fait qu'ajouter.
Ne change ni le statut, ni le prix, ni le stock.

Variables : SHOPIFY_SHOP, SHOPIFY_CLIENT_ID, SHOPIFY_CLIENT_SECRET, SIMULATION (1 = rapport seulement).
"""
import gzip
import json
import os
import sys
import time
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor

from sync_sifam import Shopify, log

PREFIXE = 'LAR-'
MAX_TAGS = 248            # limite Shopify 250, petite marge
MAX_EXTRA_PAR_MOTO = 18   # la page véhicule ne peut afficher que 20 pièces de la liste complémentaire
MAX_EXTRA_OCTETS = 120 * 1024   # Shopify refuse un métachamp JSON de plus de 128 Ko
SIMULATION = os.environ.get('SIMULATION', '1') == '1'
FICHIER = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'motos_larsson.json.gz')


def resume(*lignes):
    f = os.environ.get('GITHUB_STEP_SUMMARY')
    if f:
        with open(f, 'a', encoding='utf-8') as s:
            s.write('\n'.join(lignes) + '\n')
    for l in lignes:
        log(l)


def attendre(shop, op_id):
    while True:
        time.sleep(5)
        op = shop.gql('query($id: ID!) { node(id: $id) { ... on BulkOperation { status errorCode url objectCount } } }',
                      {'id': op_id})['node']
        if op['status'] in ('COMPLETED', 'FAILED', 'CANCELED', 'EXPIRED'):
            return op


def lire_fiches(shop):
    q = '''{ products(query: "sku:%s*") { edges { node {
          id handle productType tags
          ids: metafield(namespace: "moto", key: "ids") { value }
          variants(first: 1) { edges { node { sku } } } } } } }''' % PREFIXE
    r = shop.gql('mutation($q: String!) { bulkOperationRunQuery(query: $q) { bulkOperation { id } userErrors { message } } }', {'q': q})
    if r['bulkOperationRunQuery']['userErrors']:
        raise RuntimeError(r['bulkOperationRunQuery']['userErrors'])
    op = attendre(shop, r['bulkOperationRunQuery']['bulkOperation']['id'])
    if op['status'] != 'COMPLETED':
        raise RuntimeError(f"lecture Shopify en échec : {op['status']} {op.get('errorCode')}")
    produits, sku_de = {}, {}
    if op.get('url'):
        with urllib.request.urlopen(op['url'], timeout=600) as f:
            for ligne in f:
                n = json.loads(ligne)
                if 'handle' in n:
                    produits[n['id']] = dict(handle=n['handle'], type=n.get('productType') or '', tags=n.get('tags') or [],
                                             ids=(n.get('ids') or {}).get('value') or '')
                elif n.get('sku') and n.get('__parentId'):
                    sku_de[n['__parentId']] = n['sku'].strip()
    for pid, sku in sku_de.items():
        if pid in produits:
            produits[pid]['sku'] = sku
    return {pid: p for pid, p in produits.items() if p.get('sku', '').startswith(PREFIXE)}


def envoyer_groupe(shop, mutation, lignes):
    """Opération groupée (bulk) : envoie le fichier JSONL puis lance la mutation pour chaque ligne."""
    corps = ''.join(json.dumps(l, ensure_ascii=False) + '\n' for l in lignes).encode('utf-8')
    r = shop.gql('''mutation($i: [StagedUploadInput!]!) { stagedUploadsCreate(input: $i) {
                      stagedTargets { url parameters { name value } } userErrors { message } } }''',
                 {'i': [{'resource': 'BULK_MUTATION_VARIABLES', 'filename': 'motos.jsonl', 'mimeType': 'text/jsonl', 'httpMethod': 'POST'}]})
    st = r['stagedUploadsCreate']
    if st['userErrors']:
        raise RuntimeError(st['userErrors'])
    cible = st['stagedTargets'][0]
    limite = uuid.uuid4().hex
    morceaux = []
    for p in cible['parameters']:
        morceaux.append(f'--{limite}\r\nContent-Disposition: form-data; name="{p["name"]}"\r\n\r\n{p["value"]}\r\n'.encode())
    morceaux.append(f'--{limite}\r\nContent-Disposition: form-data; name="file"; filename="motos.jsonl"\r\nContent-Type: text/jsonl\r\n\r\n'.encode())
    morceaux.append(corps)
    morceaux.append(f'\r\n--{limite}--\r\n'.encode())
    req = urllib.request.Request(cible['url'], b''.join(morceaux), {'Content-Type': f'multipart/form-data; boundary={limite}'})
    with urllib.request.urlopen(req, timeout=600) as f:
        f.read()
    chemin = next(p['value'] for p in cible['parameters'] if p['name'] == 'key')
    r = shop.gql('''mutation($m: String!, $p: String!) { bulkOperationRunMutation(mutation: $m, stagedUploadPath: $p) {
                      bulkOperation { id } userErrors { message } } }''', {'m': mutation, 'p': chemin})
    if r['bulkOperationRunMutation']['userErrors']:
        raise RuntimeError(r['bulkOperationRunMutation']['userErrors'])
    op = attendre(shop, r['bulkOperationRunMutation']['bulkOperation']['id'])
    erreurs = 0
    exemples = []
    if op.get('url'):
        with urllib.request.urlopen(op['url'], timeout=600) as f:
            for ligne in f:
                n = json.loads(ligne)
                ue = (((n.get('data') or {}).get('productUpdate') or {}).get('userErrors')) or n.get('errors')
                if ue:
                    erreurs += 1
                    if len(exemples) < 5:
                        exemples.append(json.dumps(ue, ensure_ascii=False)[:300])
    return op['status'], op.get('objectCount'), erreurs, exemples


def main():
    with gzip.open(FICHIER, 'rt', encoding='utf-8') as f:
        motos = json.load(f)          # sku -> "id:1998-2002,2004-2006;id2:…"
    shop = Shopify()
    fiches = lire_fiches(shop)
    resume(f'## Motos sur les fiches Larsson ({"SIMULATION" if SIMULATION else "écriture"})',
           f'- Fiches Larsson trouvées sur Shopify : {len(fiches)}',
           f'- Fiches avec des motos reconnues dans le fichier : {sum(1 for p in fiches.values() if p["sku"] in motos)}')

    # liste complémentaire existante (SIFAM) : on retire d'anciennes entrées Larsson, on garde le reste
    d = shop.gql('{ shop { id extra: metafield(namespace: "moto", key: "extra") { value } } }')['shop']
    shop_id = d['id']
    extra = json.loads((d.get('extra') or {}).get('value') or '{"h":[],"t":[],"v":{}}')
    handles_larsson = {p['handle'] for p in fiches.values()}
    garder = [i for i, h in enumerate(extra['h']) if h not in handles_larsson]
    nouvel_index = {old: new for new, old in enumerate(garder)}
    ext = {'h': [extra['h'][i] for i in garder], 't': [extra['t'][i] for i in garder], 'v': {}}
    for mid, L in extra.get('v', {}).items():
        L2 = [nouvel_index[i] for i in L if i in nouvel_index]
        if L2:
            ext['v'][mid] = L2

    lignes, nb_tags, debord, perdus = [], 0, 0, 0
    # les fiches qui débordent en dernier, en commençant par celles qui ont le moins de motos
    ordre = sorted(fiches.items(), key=lambda kv: len(motos.get(kv[1]['sku'], '').split(';')))
    for pid, p in ordre:
        val = motos.get(p['sku'])
        if not val:
            continue
        ids = [x.split(':')[0] for x in val.split(';')]
        tags = list(p['tags'])
        deja = set(tags)
        a_mettre = [f'moto-{i}' for i in ids if f'moto-{i}' not in deja]
        place = max(0, MAX_TAGS - len(tags))
        en_tags = a_mettre[:place]
        reste = [t[5:] for t in a_mettre[place:]]
        if reste:
            debord += 1
            # répartir le surplus : on garde en étiquettes les motos déjà chargées dans la liste complémentaire
            charge = {i: len(ext['v'].get(i, [])) for i in ids}
            tous = sorted([t[5:] for t in a_mettre], key=lambda i: -charge[i])
            en_tags = [f'moto-{i}' for i in tous[:place]]
            reste = tous[place:]
            idx = None
            for i in reste:
                if len(ext['v'].get(i, [])) >= MAX_EXTRA_PAR_MOTO:
                    perdus += 1
                    continue
                if idx is None:
                    idx = len(ext['h'])
                    ext['h'].append(p['handle'])
                    ext['t'].append(p['type'])
                ext['v'].setdefault(i, []).append(idx)
        nb_tags += len(en_tags)
        entree = {'id': pid}
        if en_tags:
            entree['tags'] = tags + en_tags
        if p['ids'] != val:
            entree['metafields'] = [{'namespace': 'moto', 'key': 'ids', 'type': 'multi_line_text_field', 'value': val}]
        if len(entree) > 1:
            lignes.append({'product': entree})

    def taille(e):
        return len(json.dumps(e, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))

    retires = 0
    if taille(ext) > MAX_EXTRA_OCTETS:
        # on retire d'abord les pièces Larsson les plus « universelles » (celles qui citent le plus de motos)
        nb_motos = {p['handle']: len(motos.get(p['sku'], '').split(';')) for p in fiches.values()}
        candidats = sorted([i for i, h in enumerate(ext['h']) if h in handles_larsson], key=lambda i: -nb_motos.get(ext['h'][i], 0))
        enlever = set()
        for i in candidats:
            enlever.add(i)
            for mid in list(ext['v']):
                ext['v'][mid] = [x for x in ext['v'][mid] if x != i]
                if not ext['v'][mid]:
                    del ext['v'][mid]
            retires += 1
            if taille(ext) <= MAX_EXTRA_OCTETS:
                break
    resume(f'- Fiches à mettre à jour : {len(lignes)}',
           f'- Étiquettes moto ajoutées : {nb_tags}',
           f'- Fiches qui dépassent 250 étiquettes (surplus en liste complémentaire) : {debord}',
           f'- Liaisons non posées (moto déjà pleine dans la liste complémentaire) : {perdus}',
           f'- Fiches très universelles retirées de la liste complémentaire (limite 128 Ko) : {retires}',
           f'- Taille de la liste complémentaire : {taille(ext) // 1024} Ko')
    if SIMULATION:
        resume('Simulation : rien n\'a été écrit.')
        return 0

    mutation = '''mutation call($product: ProductUpdateInput!) { productUpdate(product: $product) { product { id } userErrors { field message } } }'''
    total_err = 0
    groupe_ok = True
    try:
        for i in range(0, len(lignes), 20000):
            statut, n, err, ex = envoyer_groupe(shop, mutation, lignes[i:i + 20000])
            total_err += err
            resume(f'- Envoi groupé {i // 20000 + 1} : {statut}, {n} lignes traitées, {err} erreurs', *[f'  - {e}' for e in ex])
    except RuntimeError as e:
        if 'ACCESS_DENIED' not in str(e) and 'Access denied' not in str(e):
            raise
        groupe_ok = False
        resume("- Opération groupée non autorisée pour l'application : écriture fiche par fiche (plus lent, reprise possible).")
    if not groupe_ok:
        compte = {'ok': 0, 'err': 0}
        exemples = []
        debut = time.time()

        def une(ligne):
            try:
                ue = shop.gql(mutation, ligne)['productUpdate']['userErrors']
            except Exception as e:  # on continue, la fiche sera reprise au prochain lancement
                ue = [{'message': str(e)[:200]}]
            if ue:
                compte['err'] += 1
                if len(exemples) < 5:
                    exemples.append(json.dumps(ue, ensure_ascii=False)[:300])
            else:
                compte['ok'] += 1
            n = compte['ok'] + compte['err']
            if n % 2000 == 0:
                log(f'{n}/{len(lignes)} fiches traitées ({int(time.time() - debut)} s)')

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(une, lignes))
        total_err += compte['err']
        resume(f"- Fiches mises à jour : {compte['ok']}, erreurs : {compte['err']}", *[f'  - {e}' for e in exemples])
    r = shop.gql('mutation($m: [MetafieldsSetInput!]!) { metafieldsSet(metafields: $m) { userErrors { message } } }',
                 {'m': [{'ownerId': shop_id, 'namespace': 'moto', 'key': 'extra', 'type': 'json', 'value': json.dumps(ext, ensure_ascii=False, separators=(',', ':'))}]})
    ue = r['metafieldsSet']['userErrors']
    resume(f'- Liste complémentaire : {"ERREUR " + json.dumps(ue, ensure_ascii=False) if ue else "à jour"}')
    return 1 if (total_err or ue) else 0


if __name__ == '__main__':
    sys.exit(main())
