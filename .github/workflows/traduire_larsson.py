# VERSION 1 du 05/12/2026 (traduit en français les phrases restées en allemand dans les fiches Larsson)
"""Remplace, dans la description des fiches Larsson listées, chaque phrase allemande par sa traduction française.
Table : traductions_larsson.json.gz (même dossier que ce script). Ne touche à rien d'autre (prix, stock, photos...).
Relançable : une phrase déjà traduite n'est plus trouvée, la fiche est ignorée.
Variables : SHOPIFY_SHOP, SHOPIFY_CLIENT_ID, SHOPIFY_CLIENT_SECRET, SIMULATION (1 = compte seulement).
"""
import gzip
import html
import json
import os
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
    with gzip.open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'traductions_larsson.json.gz'), 'rt', encoding='utf-8') as f:
        d = json.load(f)
    table = sorted(d['traductions'].items(), key=lambda kv: -len(kv[0]))   # les plus longues d'abord
    shop = Shopify()
    fiches = {}
    skus = d['skus']
    for i in range(0, len(skus), 40):
        q = ' OR '.join(f'sku:LAR-{s}' for s in skus[i:i + 40])
        r = shop.gql('query($q: String) { products(first: 100, query: $q) { nodes { id descriptionHtml } } }', {'q': q})
        for n in r['products']['nodes']:
            fiches[n['id']] = n['descriptionHtml'] or ''
    log(f'{len(fiches)} fiches lues sur {len(skus)} attendues')
    a_ecrire = {}
    for pid, body in fiches.items():
        nouveau = body
        for de, fr in table:
            if de in nouveau:
                nouveau = nouveau.replace(de, html.escape(fr, quote=False))
        if nouveau != body:
            a_ecrire[pid] = nouveau
    compte = {'ok': 0, 'err': 0}
    if not SIMULATION:
        def une(item):
            pid, body = item
            try:
                ue = shop.gql('mutation($p: ProductUpdateInput!) { productUpdate(product: $p) { userErrors { message } } }',
                              {'p': {'id': pid, 'descriptionHtml': body}})['productUpdate']['userErrors']
            except Exception as e:
                ue = [{'message': str(e)[:200]}]
            compte['err' if ue else 'ok'] += 1
        with ThreadPoolExecutor(4) as ex:
            list(ex.map(une, a_ecrire.items()))
    resume('## Traduction des descriptions Larsson',
           f'- Mode : {"SIMULATION (rien écrit)" if SIMULATION else "réel"}',
           f'- Fiches lues : {len(fiches)} — fiches contenant de l\'allemand : {len(a_ecrire)}',
           f'- Fiches traduites : {compte["ok"]} — erreurs : {compte["err"]}')


if __name__ == '__main__':
    main()
