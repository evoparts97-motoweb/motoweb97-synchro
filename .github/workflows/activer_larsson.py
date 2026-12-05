# VERSION 1 du 05/12/2026
"""Passe en ACTIF les fiches Larsson (SKU LAR-*) encore en brouillon.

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


def main():
    shop = Shopify()
    ids, apres = [], None
    while True:
        d = shop.gql('''query($a: String) { products(first: 250, after: $a, query: "sku:LAR-* status:draft") {
                          pageInfo { hasNextPage endCursor } nodes { id } } }''', {'a': apres})['products']
        ids += [n['id'] for n in d['nodes']]
        if not d['pageInfo']['hasNextPage']:
            break
        apres = d['pageInfo']['endCursor']
    resume('## Mise en ligne des fiches Larsson (' + ('SIMULATION' if SIMULATION else 'écriture') + ')',
           f'- Fiches Larsson en brouillon : {len(ids)}')
    if SIMULATION or not ids:
        return 0
    m = 'mutation($id: ID!) { productUpdate(product: {id: $id, status: ACTIVE}) { userErrors { message } } }'
    compte = {'ok': 0, 'err': 0}
    debut = time.time()

    def une(pid):
        try:
            ue = shop.gql(m, {'id': pid})['productUpdate']['userErrors']
        except Exception as e:
            ue = [{'message': str(e)[:200]}]
        compte['err' if ue else 'ok'] += 1
        n = compte['ok'] + compte['err']
        if n % 2000 == 0:
            log(f'{n}/{len(ids)} fiches traitées ({int(time.time() - debut)} s)')

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(une, ids))
    resume(f"- Fiches passées en actif : {compte['ok']}, erreurs : {compte['err']} (relancer pour reprendre les erreurs)")
    return 0


if __name__ == '__main__':
    sys.exit(main())
