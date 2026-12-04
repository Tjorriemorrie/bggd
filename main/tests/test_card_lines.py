from decimal import Decimal

from django.test import RequestFactory, TestCase
from django.urls import resolve
from django.utils import timezone

from main.constants import CATEGORY_ACCESSORIES, CATEGORY_CARD_GAME
from main.models import Listing, Shop
from main.views import CardListView


class CardLineTests(TestCase):
    """The card games sheet shows one card game line at a time, ahead of search and sort."""

    @classmethod
    def setUpTestData(cls):
        shop = Shop.objects.create(name='Shop', slug='shop')
        rows = [
            ('MTG Bloomburrow Play Booster', CATEGORY_CARD_GAME),
            ('Magic: The Gathering - Foundations Bundle', CATEGORY_CARD_GAME),
            ('Pokémon TCG: Prismatic Evolutions Booster', CATEGORY_CARD_GAME),
            ('Pokemon TCG: Stellar Crown Elite Trainer Box', CATEGORY_CARD_GAME),
            ('Arkham Horror LCG - The Drowned City Campaign Expansion', CATEGORY_CARD_GAME),
            ('Arkham Horror: Third Edition', CATEGORY_CARD_GAME),
            ('Pokémon Card Sleeves 65ct', CATEGORY_ACCESSORIES),
        ]
        for i, (name, category) in enumerate(rows):
            Listing.objects.create(
                shop=shop,
                name=name,
                slug=f'l{i}',
                url=f'https://shop.test/{i}',
                img='',
                scraped_at=timezone.now(),
                category=category,
                in_stock=True,
                price=Decimal('100'),
            )

    def _sheet(self, line: str | None = None, query: str = ''):
        path = f'/card/{line}/' if line else '/card/'
        request = RequestFactory().get(f'{path}?{query}')
        kwargs = {'line': line} if line else {}
        response = CardListView.as_view()(request, **kwargs)
        return response.context_data, {
            row.record.name for row in response.context_data['table'].rows
        }

    def test_bare_sheet_opens_on_magic(self):
        context, names = self._sheet()
        assert context['card_line'].slug == 'mtg'
        assert not context['card_line_picked']
        assert names == {
            'MTG Bloomburrow Play Booster',
            'Magic: The Gathering - Foundations Bundle',
        }

    def test_named_line_shows_only_its_card_game_listings(self):
        context, names = self._sheet('pokemon')
        assert context['card_line_picked']
        # The sleeves are filed as Accessories, so they stay off the card games sheet.
        assert names == {
            'Pokémon TCG: Prismatic Evolutions Booster',
            'Pokemon TCG: Stellar Crown Elite Trainer Box',
        }

    def test_search_works_inside_the_line(self):
        _, names = self._sheet('pokemon', 'query=booster')
        assert names == {'Pokémon TCG: Prismatic Evolutions Booster'}

    def test_arkham_line_leaves_out_the_board_game(self):
        _, names = self._sheet('arkham-horror')
        assert names == {'Arkham Horror LCG - The Drowned City Campaign Expansion'}

    def test_unknown_line_is_not_found(self):
        assert self.client.get('/card/nope/').status_code == 404

    def test_line_url_routes_to_the_sheet(self):
        match = resolve('/card/pokemon/')
        assert match.url_name == 'card-line-list'
        assert match.kwargs == {'line': 'pokemon'}

    def test_sub_nav_marks_only_the_line_on_the_sheet(self):
        request = RequestFactory().get('/card/pokemon/')
        response = CardListView.as_view()(request, line='pokemon').render()
        html = response.content.decode()
        assert html.count('aria-current="page"') == 2  # the rail's Card Games, and the line
        assert 'aria-current="page">Pokémon</a>' in html
