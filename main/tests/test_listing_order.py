from decimal import Decimal

from django.test import RequestFactory, TestCase
from django.utils import timezone

from main.constants import CATEGORY_CARD_GAME
from main.models import Listing, Shop
from main.views import CardListView


class CardListStockFirstTests(TestCase):
    """In-stock listings lead the cards sheet under a search and under every column sort."""

    @classmethod
    def setUpTestData(cls):
        shop = Shop.objects.create(name='Shop', slug='shop')
        # Sold-out rows are named and priced so a naive sort would put them first.
        # All are Magic, the line the sheet opens on.
        rows = [
            ('MTG A Card Game', True, Decimal('900')),
            ('MTG Card Clash', True, Decimal('100')),
            ('MTG Aardvark Cards', False, None),
            ('MTG Zebra Cards', False, Decimal('50')),
            ('MTG Unrelated', False, None),
        ]
        for i, (name, in_stock, price) in enumerate(rows):
            Listing.objects.create(
                shop=shop,
                name=name,
                slug=f'l{i}',
                url=f'https://shop.test/{i}',
                img='',
                scraped_at=timezone.now(),
                category=CATEGORY_CARD_GAME,
                in_stock=in_stock,
                price=price,
            )

    def _sheet(self, query: str):
        response = CardListView.as_view()(RequestFactory().get(f'/card/?{query}'))
        table = response.context_data['table']
        return table, [row.record for row in table.paginated_rows]

    def test_search_keeps_in_stock_on_top_under_every_sort(self):
        for sort in ['', 'name', '-name', 'shop', 'price', '-price', 'discount', '-discount']:
            with self.subTest(sort=sort):
                _, records = self._sheet(f'query=card&sort={sort}')
                assert [r.in_stock for r in records] == [True, True, False, False]

    def test_search_still_filters_and_sorts_within_stock(self):
        _, records = self._sheet('query=card&sort=name')
        assert [r.name for r in records] == [
            'MTG A Card Game',
            'MTG Card Clash',
            'MTG Aardvark Cards',
            'MTG Zebra Cards',
        ]

    def test_stock_column_cannot_be_sorted(self):
        table, records = self._sheet('query=card&sort=in_stock')
        assert not table.columns['in_stock'].orderable
        assert [r.in_stock for r in records] == [True, True, False, False]
