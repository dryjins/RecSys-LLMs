"""Focused safety/contract tests. Fake generators are not model evidence."""
import copy
import hashlib
import json
import lzma
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import news_rag as rag

MODULES = rag.baseline_modules(rag.HERE.parent / 'far-trans-llm')
ADAPTER, RANKER, ENCODER = MODULES
ISIN = 'US0378331005'
IDS = [ISIN] + [f'ID{i:02}' for i in range(19)]
MAPPING = {ISIN: rag.MAPPING[ISIN]}


def article(**changes):
    row = dict(date_publish='2021-05-01 12:00:00', date_download='2021-05-02',
               date_modify=None, url='https://example.test/a', title='Apple chips',
               maintext='Apple chips research', mentioned_companies=['AAPL'],
               related_companies=['MSFT'], sentiment='SECRET', emotion='SECRET',
               next_day_price_AAPL='SECRET')
    row.update(changes)
    return row


def filtered(rows):
    return rag.filter_news(rows, '2021-06-01', MAPPING)


def fixture(directory, **changes):
    archive = directory / 'news.xz'
    with lzma.open(archive, 'wt') as stream:
        json.dump([article()], stream)
    args = SimpleNamespace(news_archive=archive,
                           expected_news_sha256=hashlib.sha256(archive.read_bytes()).hexdigest(),
                           cutoff='2021-06-01', lookback_days=90, excerpt_chars=600,
                           articles=3, history_events=15, shuffle_seed=None, mode='tfidf',
                           output_dir=directory / 'output', prepare_only=True,
                           model='fake-not-a-model-result', revision=None, device='cpu',
                           allow_download=False, on_invalid='error')
    args.__dict__.update(changes)
    context = {'cutoff': args.cutoff, 'candidate_assets': [{'id': i} for i in IDS],
               'eligible_asset_ids': IDS, 'profile': {}}
    assets = {i: {'timestamp': '2021-01-01', 'assetName': 'Apple' if i == ISIN else i,
                  'sector': 'Technology'} for i in IDS}
    starter = SimpleNamespace(validate_ranking=lambda ranking, ids: None)
    manifest = {'users': ['u'], 'cutoff': args.cutoff, 'candidate_count': 20}
    bundle = (starter, assets, {'u': {ISIN: 1}}, {'u': {'future'}}, {'u': context},
              {'u': {}}, {'u': [('2021-01-01', ISIN, 'Buy')]}, {}, manifest)
    return args, bundle


class NewsTests(unittest.TestCase):
    def test_utc_midnight_and_offset(self):
        self.assertEqual(rag.utc('2021-06-01').isoformat(), '2021-06-01T00:00:00+00:00')
        self.assertEqual(rag.utc('2021-06-01T02:00:00+02:00'), rag.utc('2021-06-01'))

    def test_publication_and_download_exclusive(self):
        for key in ('date_publish', 'date_download'):
            for value in (None, '', 'invalid', '2021-06-01', '2022-01-01'):
                with self.subTest(key=key, value=value):
                    self.assertFalse(filtered([article(**{key: value})])[0])

    def test_modification_boundary_and_invalid(self):
        for value in ('2021-06-01', '2022-01-01', 'invalid'):
            self.assertFalse(filtered([article(date_modify=value)])[0])
        self.assertEqual(len(filtered([article(date_modify='2021-05-31')])[0]), 1)

    def test_missing_modification_counted(self):
        docs, counts = filtered([article()])
        self.assertEqual(counts['accepted_missing_modification_version_uncertainty'], 1)
        self.assertNotIn('modification_time', docs[0])

    def test_lookback_boundary(self):
        docs, _ = filtered([article(date_publish='2021-03-03', date_download='2021-03-03')])
        self.assertEqual(len(docs), 1)
        self.assertFalse(filtered([article(date_publish='2021-03-02T23:59:59')])[0])

    def test_url_dedup(self):
        docs, counts = filtered([article(), article(title='duplicate')])
        self.assertEqual(len(docs), 1)
        self.assertEqual(counts['excluded_duplicate_url'], 1)

    def test_whitelist_and_excerpt(self):
        docs, _ = filtered([article(maintext='x' * 1000)])
        self.assertNotIn('SECRET', json.dumps(docs))
        self.assertEqual(len(docs[0]['excerpt']), 600)
        self.assertEqual(set(docs[0]), {'id', 'title', 'source_url', 'publication_time',
                                       'download_time', 'mentioned_tickers', 'excerpt',
                                       'linked_asset_isins'})

    def test_direct_mentions_only_and_mapping(self):
        self.assertFalse(filtered([article(mentioned_companies=['MSFT'], related_companies=['AAPL'])])[0])
        self.assertEqual(filtered([article()])[0][0]['linked_asset_isins'], [ISIN])
        self.assertEqual(len(rag.MAPPING), 6)
        self.assertFalse(rag.filter_news([article()], '2021-06-01', {})[0])

    def test_empty_evidence_exact_prompt(self):
        self.assertEqual(rag.evidence_prompt('original\n\u00e9', []), 'original\n\u00e9')
        self.assertEqual(rag.retrieve([], IDS, 'query', 'tfidf', ENCODER), [])

    def test_recent_ties_and_candidate_linking(self):
        docs, _ = filtered([article(url='b'), article(url='a'), article(url='c', date_publish='2021-05-03')])
        result = rag.retrieve(docs, IDS, 'query', 'recent', ENCODER)
        self.assertEqual(result[0]['source_url'], 'c')
        self.assertEqual([d['id'] for d in result[1:]], sorted(d['id'] for d in result[1:]))
        self.assertFalse(rag.retrieve(docs, ['unmapped'], 'query', 'recent', ENCODER))

    def test_three_document_tfidf_known_overlap(self):
        docs, _ = filtered([article(url='a', title='', maintext='apple apple'),
                            article(url='b', title='', maintext='apple banana'),
                            article(url='c', title='', maintext='banana')])
        # Pure apple has cosine 1; mixed apple/banana < 1; banana = 0.
        result = rag.retrieve(docs, IDS, 'apple', 'tfidf', ENCODER)
        self.assertEqual([d['source_url'] for d in result], ['a', 'b', 'c'])
        self.assertEqual(result, rag.retrieve(list(reversed(docs)), IDS, 'apple', 'tfidf', ENCODER))

    def test_query_future_labels_independent_and_bounded_sectors(self):
        with tempfile.TemporaryDirectory() as temp:
            _, bundle = fixture(Path(temp))
            context, assets, history = bundle[4]['u'], bundle[1], bundle[2]['u']
            query = rag.query_text(context, assets, history, MAPPING)
            changed = copy.deepcopy(context)
            changed['future_purchases'] = ['SECRET']
            self.assertEqual(query, rag.query_text(changed, assets, history, MAPPING))
            self.assertNotIn('SECRET', query)

    def test_strict_parser_and_repair(self):
        valid = json.dumps(IDS[:10])
        self.assertEqual(RANKER.parse_ranking(valid, set(IDS)), (IDS[:10], False))
        self.assertTrue(RANKER.parse_ranking('```json\n' + valid + '\n```', set(IDS))[1])
        for raw in (json.dumps(IDS[:9]), json.dumps([IDS[0]] * 10),
                    json.dumps(IDS[:9] + ['outside'])):
            with self.assertRaises(ValueError):
                RANKER.parse_ranking(raw, set(IDS))

    def test_stream_archive_and_sha_override(self):
        with tempfile.TemporaryDirectory() as temp:
            args, _ = fixture(Path(temp))
            self.assertEqual(list(rag.iter_archive(args.news_archive)), [article()])
            self.assertEqual(rag.verify_archive(args.news_archive, args.expected_news_sha256), args.expected_news_sha256)
            for expected in ('', rag.EXPECTED_SHA256):
                with self.assertRaises(ValueError):
                    rag.verify_archive(args.news_archive, expected)
            for payload in ('[]', '[{} , {}]', '[{}', '[{},]', '{}', '[] trailing'):
                with lzma.open(args.news_archive, 'wt') as stream:
                    stream.write(payload)
                if payload in ('[]', '[{} , {}]'):
                    self.assertIsInstance(list(rag.iter_archive(args.news_archive)), list)
                else:
                    with self.assertRaises(ValueError):
                        list(rag.iter_archive(args.news_archive))

    def test_prepare_all_modes_identical_candidates_no_runtime(self):
        with tempfile.TemporaryDirectory() as temp:
            args, bundle = fixture(Path(temp))
            rows = []
            for mode in ('none', 'recent', 'tfidf'):
                args.mode, args.output_dir = mode, Path(temp) / mode
                with patch('runtime.LocalGenerator', side_effect=AssertionError('No model in preparation')):
                    rag.run(args, bundle, MODULES)
                rows.append(json.loads((args.output_dir / 'prompts.jsonl').read_text()))
                self.assertFalse((args.output_dir / 'metrics.json').exists())
            self.assertTrue(all(row['candidate_ids'] == IDS for row in rows))
            self.assertEqual(rows[0]['prompt'], RANKER.build_prompt(bundle[4]['u'], bundle[1], bundle[2]['u'], bundle[6]['u']))
            self.assertNotEqual(rows[0]['prompt'], rows[2]['prompt'])

    def test_fake_generator_fallback_and_saved_responses(self):
        with tempfile.TemporaryDirectory() as temp:
            args, bundle = fixture(Path(temp), prepare_only=False, on_invalid='fallback')
            generator = SimpleNamespace(metadata={'fake': True},
                                        generate=lambda prompt, max_new_tokens: {'text': 'invalid', 'input_tokens': 123})
            with patch.object(ADAPTER, 'save_results') as save:
                result = rag.run(args, bundle, MODULES, generator)
            self.assertEqual(result['raw_invalid_count'], 1)
            self.assertEqual(save.call_args.args[2]['u']['news_rag_tfidf'], IDS[:10])
            response = json.loads((args.output_dir / 'final_responses.jsonl').read_text())
            self.assertTrue(response['fallback'])
            self.assertEqual(response['input_tokens'], 123)

    def test_fake_generator_error_is_not_silent_fallback(self):
        with tempfile.TemporaryDirectory() as temp:
            args, bundle = fixture(Path(temp), prepare_only=False)
            generator = SimpleNamespace(generate=lambda prompt, max_new_tokens: {'text': 'invalid'})
            with self.assertRaises(ValueError):
                rag.run(args, bundle, MODULES, generator)
            response = json.loads((args.output_dir / 'responses.jsonl').read_text())
            self.assertFalse(response['fallback'])
            self.assertFalse((args.output_dir / 'final_responses.jsonl').exists())

    def test_history_only_links_are_not_candidates(self):
        docs, _ = filtered([article()])
        for mode in ('recent', 'tfidf'):
            evidence = rag.retrieve(docs, ['other'], 'Apple', mode, ENCODER, history_ids=[ISIN])
            self.assertEqual(evidence[0]['linked_candidate_isins'], [])
            self.assertEqual(evidence[0]['linked_history_isins'], [ISIN])
            self.assertNotIn('linked_asset_isins', evidence[0])
            self.assertFalse(rag.retrieve(docs, ['other'], 'Apple', mode, ENCODER))

    def test_history_query_bounded_and_unrelated_future_assets_ignored(self):
        with tempfile.TemporaryDirectory() as temp:
            _, bundle = fixture(Path(temp))
            context, assets = bundle[4]['u'], bundle[1]
            context['candidate_assets'] = [{'id': 'other'}]
            query = rag.query_text(context, assets, {ISIN: 1}, MAPPING)
            self.assertIn('Past buy issuers (not current holdings): Apple', query)
            changed = dict(assets, FUTURE={'timestamp': '2022-01-01', 'assetName': 'SECRET'})
            self.assertEqual(query, rag.query_text(context, changed, {ISIN: 1}, MAPPING))
            self.assertNotIn('SECRET', query)

    def test_history_scope_modes_keep_twenty_candidates_and_ignore_truth(self):
        with tempfile.TemporaryDirectory() as temp:
            args, bundle = fixture(Path(temp))
            # Apple is eligible and bought in the past, but is not a candidate.
            ids = ['other'] + IDS[1:]
            bundle[4]['u']['eligible_asset_ids'] = IDS + ['other']
            bundle[1]['other'] = dict(bundle[1][ISIN], assetName='Other')
            bundle[4]['u']['candidate_assets'] = [{'id': i} for i in ids]
            rows = []
            for mode in ('none', 'recent', 'tfidf'):
                args.mode, args.output_dir = mode, Path(temp) / mode
                rag.run(args, bundle, MODULES)
                rows.append(json.loads((args.output_dir / 'prompts.jsonl').read_text()))
            self.assertTrue(all(r['candidate_ids'] == ids and len(ids) == 20 for r in rows))
            self.assertFalse(rows[0]['evidence'])
            self.assertEqual(rows[2]['evidence'][0]['linked_candidate_isins'], [])
            self.assertEqual(rows[2]['evidence'][0]['linked_history_isins'], [ISIN])
            bundle[3]['u'] = {'SECRET_FUTURE', ISIN}
            args.output_dir = Path(temp) / 'changed_truth'
            rag.run(args, bundle, MODULES)
            self.assertEqual(rows[2], json.loads((args.output_dir / 'prompts.jsonl').read_text()))

    def test_candidate_scope_reports_history_separately_without_retrieving_it(self):
        with tempfile.TemporaryDirectory() as temp:
            args, bundle = fixture(Path(temp), evidence_scope='candidates')
            bundle[4]['u']['eligible_asset_ids'] = IDS + ['other']
            bundle[1]['other'] = dict(bundle[1][ISIN], assetName='Other')
            bundle[4]['u']['candidate_assets'] = [{'id': 'other'}] + [{'id': i} for i in IDS[1:]]
            manifest = rag.run(args, bundle, MODULES)
            self.assertEqual(manifest['coverage_by_user']['u'],
                             {'candidate_linked': 0, 'history_linked': 1, 'scope_linked': 0})
            self.assertEqual(manifest['users_with_evidence'], 0)
            record = json.loads((args.output_dir / 'prompts.jsonl').read_text())
            self.assertTrue(record['empty_evidence_original_prompt'])


    def test_market_context_unmapped_corpus_and_exact_links(self):
        docs, counts = rag.filter_news([article(mentioned_companies=[]),
                                       article(url='mapped')], '2021-06-01', MAPPING,
                                      evidence_scope='market-context')
        self.assertEqual(len(docs), 2)
        self.assertEqual(counts['included_without_curated_issuer'], 1)
        for mode in ('recent', 'tfidf'):
            hits = rag.retrieve(docs, ['other'], 'Greek technology', mode, ENCODER,
                                evidence_scope='market-context')
            self.assertEqual(len(hits), 2)
            self.assertTrue(all(h['relevance_type'] == 'market_or_sector_context' for h in hits))
            self.assertTrue(all(h['linked_candidate_isins'] == [] and
                                h['linked_history_isins'] == [] for h in hits))
        self.assertFalse(rag.retrieve(docs, ['other'], '', 'none', ENCODER,
                                     evidence_scope='market-context'))

    def test_market_query_country_requires_observed_asof_market(self):
        with tempfile.TemporaryDirectory() as temp:
            _, bundle = fixture(Path(temp))
            context, assets, history = bundle[4]['u'], bundle[1], bundle[2]['u']
            self.assertNotIn('Greece', rag.market_query(context, assets, history, MAPPING))
            assets[ISIN]['marketID'] = 'XATH'
            query = rag.market_query(context, assets, history, MAPPING)
            self.assertIn('Greece Greek Athens', query)
            context['future_purchases'] = ['SECRET']
            self.assertEqual(query, rag.market_query(context, assets, history, MAPPING))
            assets[ISIN]['timestamp'] = '2022-01-01'
            self.assertNotIn('Greece', rag.market_query(context, assets, history, MAPPING))

    def test_market_modes_same_candidates_and_no_future_fields(self):
        with tempfile.TemporaryDirectory() as temp:
            args, bundle = fixture(Path(temp), evidence_scope='market-context')
            rows = []
            for mode in ('none', 'recent', 'tfidf'):
                args.mode, args.output_dir = mode, Path(temp) / mode
                rag.run(args, bundle, MODULES)
                record = json.loads((args.output_dir / 'prompts.jsonl').read_text())
                rows.append(record)
                self.assertNotIn('SECRET', record['prompt'])
                self.assertNotIn('next_day_price', record['prompt'])
            self.assertTrue(all(r['candidate_ids'] == IDS for r in rows))
            self.assertEqual([len(r['evidence']) for r in rows], [0, 1, 1])


if __name__ == '__main__':
    unittest.main()
