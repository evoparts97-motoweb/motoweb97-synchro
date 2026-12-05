# VERSION 2 du 05/12/2026 (publie aussi les fiches sur la boutique en ligne)
"""Passe en ACTIF les fiches Larsson (SKU LAR-*) encore en brouillon, puis les publie sur la boutique en ligne.

Utile tant que la boutique est protégée par mot de passe : seules les personnes qui ont le mot de passe les voient.
Ne touche ni aux prix, ni au stock, ni aux fiches archivées. Reprise possible : relancer ne traite que ce qui reste.
Variables : SHOPIFY_SHOP, SHOPIFY_CLIENT_ID, SHOPIFY_CLIENT_SECRET, SIMULATION (1 = compte seulement).
"""
import os
import sys
import time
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


def main():
    shop = Shopify()
    brouillons = lister(shop, 'sku:LAR-* status:draft')
    resume('## Mise en ligne des fiches Larsson (' + ('SIMULATION' if SIMULATION else 'écriture') + ')',
           f'- Fiches Larsson en brouillon : {len(brouillons)}')
    if not SIMULATION and brouillons:
        c = traiter(shop, brouillons, 'mutation($id: ID!) { productUpdate(product: {id: $id, status: ACTIVE}) { userErrors { message } } }',
                    'productUpdate', lambda pid: {'id': pid})
        resume(f"- Fiches passées en actif : {c['ok']}, erreurs : {c['err']}")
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
