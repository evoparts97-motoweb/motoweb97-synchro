# VERSION 3 du 05/12/2026 (publie les fiches + rattache leur stock au dépôt Le Gosier)
"""Passe en ACTIF les fiches Larsson (SKU LAR-*) encore en brouillon, puis les publie sur la boutique en ligne.

Utile tant que la boutique est protégée par mot de passe : seules les personnes qui ont le mot de passe les voient.
Ne touche ni aux prix, ni au stock, ni aux fiches archivées. Reprise possible : relancer ne traite que ce qui reste.
Variables : SHOPIFY_SHOP, SHOPIFY_CLIENT_ID, SHOPIFY_CLIENT_SECRET, SIMULATION (1 = compte seulement).
"""
import os
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from sync_sifam import Shopify, log

SIMULATION = os.environ.get('SIMULATION', '1') == '1'


def resume(*lignes):
    f = os.environ.get('GITHUB_STEP_SUMMARY')
    if f:
        with open(f, 'a', encoding='utf-8') as s:
            s.write('\n'.join(lignes) + '\n')
    for l in lignes:
        log(l)


def lister(shop, filtre):
    ids, apres = [], None
    while True:
        d = shop.gql('''query($a: String, $q: String) { products(first: 250, after: $a, query: $q) {
                          pageInfo { hasNextPage endCursor } nodes { id } } }''', {'a': apres, 'q': filtre})['products']
        ids += [n['id'] for n in d['nodes']]
        if not d['pageInfo']['hasNextPage']:
            break
        apres = d['pageInfo']['endCursor']
    return ids


def boutique_en_ligne(shop):
    d = shop.gql('{ publications(first: 20) { nodes { id channels(first: 5) { nodes { handle } } } } }')
    for p in d['publications']['nodes']:
        if any(c['handle'] == 'online_store' for c in p['channels']['nodes']):
            return p['id']
    raise RuntimeError('canal Boutique en ligne introuvable')


def traiter(shop, ids, mutation, cle, variables):
    compte = {'ok': 0, 'err': 0}
    debut = time.time()

    def une(pid):
        try:
            ue = shop.gql(mutation, variables(pid))[cle]['userErrors']
        except Exception as e:
            ue = [{'message': str(e)[:200]}]
        compte['err' if ue else 'ok'] += 1
        n = compte['ok'] + compte['err']
        if n % 2000 == 0:
            log(f'{n}/{len(ids)} fiches traitées ({int(time.time() - debut)} s)')

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(une, ids))
    return compte


def depot_gosier(shop):
    d = shop.gql('{ locations(first: 20) { nodes { id name fulfillsOnlineOrders isActive } } }')
    for l in d['locations']['nodes']:
        if l['isActive'] and l['fulfillsOnlineOrders'] and 'gosier' in l['name'].lower():
            return l['id']
    raise RuntimeError('dépôt Le Gosier introuvable')


def stock_gosier(shop):
    """Les fiches importées par CSV ont leur stock au dépôt « Paris », qui n'expédie pas les commandes en ligne :
    le site les affiche alors épuisées. On rattache chaque article Larsson au dépôt Le Gosier (comme SIFAM)."""
    loc = depot_gosier(shop)
    a_faire, apres = [], None
    while True:
        d = shop.gql('''query($a: String) { productVariants(first: 100, after: $a, query: "sku:LAR-*") {
                          pageInfo { hasNextPage endCursor }
                          nodes { inventoryItem { id inventoryLevels(first: 5) { nodes { location { id } } } } } } }''', {'a': apres})['productVariants']
        for n in d['nodes']:
            it = n['inventoryItem']
            if not any(l['location']['id'] == loc for l in it['inventoryLevels']['nodes']):
                a_faire.append(it['id'])
        if not d['pageInfo']['hasNextPage']:
            break
        apres = d['pageInfo']['endCursor']
    resume(f'- Articles Larsson à rattacher au dépôt Le Gosier : {len(a_faire)}')
    if SIMULATION or not a_faire:
        return
    m = '''mutation($i: ID!, $l: ID!, $k: String!) { inventoryActivate(inventoryItemId: $i, locationId: $l) @idempotent(key: $k) {
             userErrors { message } } }'''
    c = traiter(shop, a_faire, m, 'inventoryActivate', lambda i: {'i': i, 'l': loc, 'k': 'mw97-gosier-' + i.split('/')[-1] + '-' + uuid.uuid4().hex[:8]})
    resume(f"- Articles rattachés au dépôt Le Gosier : {c['ok']}, erreurs : {c['err']}")


def main():
    shop = Shopify()
    brouillons = lister(shop, 'sku:LAR-* status:draft')
    resume('## Mise en ligne des fiches Larsson (' + ('SIMULATION' if SIMULATION else 'écriture') + ')',
           f'- Fiches Larsson en brouillon : {len(brouillons)}')
    if not SIMULATION and brouillons:
        c = traiter(shop, brouillons, 'mutation($id: ID!) { productUpdate(product: {id: $id, status: ACTIVE}) { userErrors { message } } }',
                    'productUpdate', lambda pid: {'id': pid})
        resume(f"- Fiches passées en actif : {c['ok']}, erreurs : {c['err']}")
    stock_gosier(shop)
    pub = boutique_en_ligne(shop)
    non_publiees = lister(shop, 'sku:LAR-* status:active published_status:unpublished')
    resume(f'- Fiches Larsson actives non publiées sur la boutique en ligne : {len(non_publiees)}')
    if SIMULATION or not non_publiees:
        return 0
    c = traiter(shop, non_publiees, 'mutation($id: ID!, $p: ID!) { publishablePublish(id: $id, input: [{publicationId: $p}]) { userErrors { message } } }',
                'publishablePublish', lambda pid: {'id': pid, 'p': pub})
    resume(f"- Fiches publiées sur la boutique en ligne : {c['ok']}, erreurs : {c['err']} (relancer pour reprendre les erreurs)")
    return 0


if __name__ == '__main__':
    sys.exit(main())
