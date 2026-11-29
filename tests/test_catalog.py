import json
import unittest

from src.decision_agent.catalog import METRICS, catalog_payload


class CatalogTests(unittest.TestCase):
    def test_all(self):
        result = catalog_payload()
        self.assertEqual(result['status'], 'ok')
        self.assertEqual({m['id'] for m in result['metrics']}, set(METRICS))
        self.assertEqual(len(result['metrics']), 9)
        json.dumps(result)

    def test_topics(self):
        for topic in ('finance', 'operations', 'distribution'):
            result = catalog_payload(topic)
            self.assertEqual(result['status'], 'ok')
            self.assertTrue(result['metrics'])
            self.assertTrue(all(topic in METRICS[m['id']][-1] for m in result['metrics']))

    def test_invalid(self):
        for value in ('sql', None, []):
            self.assertEqual(catalog_payload(value)['status'], 'invalid_arguments')

    def test_cash_dimensions(self):
        cash = next(m for m in catalog_payload()['metrics'] if m['id'] == 'cash_balance')
        self.assertNotIn('organization', cash['group_by'])
        self.assertEqual(cash['aggregation'], 'snapshot')

    def test_native_tool(self):
        try:
            from smolagents import Tool
        except ImportError:
            self.skipTest('smolagents not installed')
        from src.decision_agent.tools import get_catalog
        self.assertIsInstance(get_catalog, Tool)
        self.assertEqual(get_catalog.name, 'get_catalog')
        self.assertEqual(json.loads(get_catalog(topic='operations'))['status'], 'ok')

if __name__ == '__main__':
    unittest.main()
