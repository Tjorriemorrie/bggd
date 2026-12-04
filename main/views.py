import logging
from decimal import Decimal, InvalidOperation

from django.core.handlers.wsgi import WSGIRequest
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.views.generic import DetailView
from django_filters.views import FilterMixin
from django_tables2 import SingleTableView

from main.card_games import CARD_LINE_GROUPS, CARD_LINES, CARD_LINES_BY_SLUG, DEFAULT_CARD_LINE
from main.constants import (
    CATEGORY_ACCESSORIES,
    CATEGORY_CARD_GAME,
    CATEGORY_OTHER,
    CATEGORY_RPG,
    CATEGORY_TABLETOP,
)
from main.filters import GameFilter, ListingFilter, ShopFilter
from main.graphs import (
    get_game_prices_graph,
    get_listing_prices_graph,
    legend_entries,
    series_track_heights,
    shop_price_index_graph,
)
from main.market import get_second_hand_market
from main.models import Game, Listing, Player, Shop
from main.plays import (
    PLAYS_MAX_PAGES,
    PLAYS_PER_PAGE,
    TOP_K,
    BggPlaysError,
    fetch_bgg_user,
    get_or_create_player,
    player_report,
    save_staged_chunk,
    stage_plays_page,
    sync_owned,
)
from main.selectors import (
    get_best_savings_games,
    get_last_scrape,
    list_back_in_stock_games,
    list_bundle_listings,
    list_expensive_unique_by_shop,
    list_newest_games,
    list_same_size_sleeve_listings,
    list_sleeve_listings,
    sort_out_of_stock_listings,
)
from main.shops import shop_enabled
from main.tables import GameTable, ListingTable, ShopTable, SleeveTable

logger = logging.getLogger(__name__)

# Charts are printed into the sheet, so plotly's own chrome stays off and the
# figure resizes with its ruled container instead of holding a fixed width.
PLOTLY_CONFIG = {'responsive': True, 'displayModeBar': False}

# A browser keeps its own pin list in localStorage. It never sends more than the
# last few, and anything past that is dropped rather than trusted.
PIN_MAX = 6


def home_view(request: WSGIRequest):
    """Home view."""
    savings = get_best_savings_games()
    bundles = list_bundle_listings()
    back_in_stock = list_back_in_stock_games()
    latest = list_newest_games()
    ctx = {
        'savings': savings,
        'bundles': bundles,
        'back_in_stock': back_in_stock,
        'latest': latest,
    }
    return TemplateResponse(request, 'main/home.html', ctx)


def about_view(request: WSGIRequest):
    """About view, holding the second-hand market charts."""
    logger.info('📈 Rendering about page')
    return TemplateResponse(request, 'main/about.html', {'nav': 'about'})


def second_hand_market_view(request: WSGIRequest):
    """Return the second-hand market charts fragment for the about page."""
    charts = get_second_hand_market() or []
    # Plotly's bundle is inlined once, by the first chart; the rest reuse it.
    rendered = [
        {
            **chart,
            'html': chart['figure'].to_html(
                full_html=False, include_plotlyjs=i == 0, config=PLOTLY_CONFIG
            ),
        }
        for i, chart in enumerate(charts)
    ]
    logger.info(f'📈 Rendered second-hand market fragment: charts={len(rendered)}')
    return TemplateResponse(request, 'main/snippet_market.html', {'charts': rendered})


def _parse_pins(raw: str) -> list[tuple[int, Decimal | None]]:
    """Read the `pk:price` pin list a browser sends, newest pin first."""
    pins = []
    for chunk in raw.split(',')[:PIN_MAX]:
        pk, _, pinned = chunk.partition(':')
        if not pk.isdigit():
            continue
        try:
            price = Decimal(pinned) if pinned else None
        except InvalidOperation:
            price = None
        pins.append((int(pk), price))
    return pins


def pinned_games_view(request: WSGIRequest):
    """Return the tray of games this browser has pinned, with their price moves."""
    pins = _parse_pins(request.GET.get('pins', ''))
    games = Game.objects.filter(pk__in=[pk for pk, _ in pins]).select_related('shop_best')
    by_pk = {game.pk: game for game in games}
    pinned = []
    for pk, pinned_price in pins:
        game = by_pk.get(pk)
        if not game:
            continue
        # Carried for the template only: what the game cost when it was pinned,
        # and which way it has moved since.
        game.pinned_price = pinned_price
        game.pinned_move = (
            game.shop_price - pinned_price
            if pinned_price and game.shop_in_stock and game.shop_price is not None
            else None
        )
        pinned.append(game)
    return TemplateResponse(request, 'main/snippet_pinned_group.html', {'pinned': pinned})


def plays_view(request: WSGIRequest):
    """Plays page: pick a BGG username to sync and score."""
    username = request.GET.get('username', '').strip()
    logger.info(f'🎲 Rendering plays page: username={username or "-"}')
    ctx = {
        'nav': 'plays',
        'username': username,
        'max_pages': PLAYS_MAX_PAGES,
        'top_k': TOP_K,
        'per_page': PLAYS_PER_PAGE,
    }
    return TemplateResponse(request, 'main/plays.html', ctx)


def plays_check_view(request: WSGIRequest):
    """Return the confirm card for a BGG username before a sync starts."""
    username = request.GET.get('username', '').strip()
    ctx = {'username': username, 'profile': None, 'error': None, 'stored': 0}
    if not username:
        ctx['error'] = 'Enter a BGG username.'
        logger.warning('⚠️ Plays check without a username')
        return TemplateResponse(request, 'main/snippet_plays_confirm.html', ctx)
    try:
        ctx['profile'] = fetch_bgg_user(username)
    except BggPlaysError as exc:
        ctx['error'] = f'BGG could not be reached: {exc}'
    if ctx['profile']:
        player = Player.objects.filter(username=ctx['profile']['username'].lower()).first()
        ctx['player'] = player
        ctx['stored'] = player.plays.count() if player else 0
    logger.info(
        f'🎲 Checked plays username: username={username}, found={bool(ctx["profile"])}, '
        f'stored={ctx["stored"]}, error={ctx["error"]}'
    )
    return TemplateResponse(request, 'main/snippet_plays_confirm.html', ctx)


@require_POST
def plays_sync_collection_view(request: WSGIRequest):
    """Sync a player's owned games; answers `queued` while BGG builds the collection."""
    username = request.POST.get('username', '').strip()
    if not username:
        logger.warning('⚠️ Collection sync without a username')
        return JsonResponse({'status': 'error', 'error': 'No username given.'}, status=400)
    player = get_or_create_player(username, request.POST.get('display_name', ''))
    try:
        owned = sync_owned(player)
    except BggPlaysError as exc:
        logger.error(f'❌ Collection sync failed: username={player.username}, error={exc}')
        return JsonResponse({'status': 'error', 'error': str(exc)}, status=502)
    status = 'queued' if owned is None else 'done'
    logger.info(f'🎲 Collection sync answered: username={player.username}, status={status}')
    return JsonResponse({'status': status, 'owned': owned})


def _sync_target(request: WSGIRequest) -> tuple[Player | None, int | None]:
    """The player and page a plays sync request names, or None for either when invalid."""
    username = request.POST.get('username', '').strip().lower()
    page = request.POST.get('page', '')
    player = Player.objects.filter(username=username).first()
    if not page.isdigit() or not 1 <= int(page) <= PLAYS_MAX_PAGES:
        logger.warning(f'⚠️ Plays sync page out of range: username={username}, page={page}')
        return player, None
    if not player:
        logger.warning(f'⚠️ Plays sync for unknown player: username={username}, page={page}')
    return player, int(page)


@require_POST
def plays_sync_page_view(request: WSGIRequest):
    """Fetch one BGG page of a player's plays and stage it for saving in chunks."""
    player, page = _sync_target(request)
    if not player or not page:
        logger.warning('⚠️ Rejected plays page sync')
        return JsonResponse({'error': 'Unknown player or page out of range.'}, status=400)
    try:
        result = stage_plays_page(player, page)
    except BggPlaysError as exc:
        logger.error(f'❌ Plays page fetch failed: username={player.username}, page={page}')
        return JsonResponse({'error': str(exc)}, status=502)
    logger.info(f'🎲 Plays page staged: username={player.username}, page={page}')
    return JsonResponse(result)


@require_POST
def plays_sync_chunk_view(request: WSGIRequest):
    """Save the next chunk of a staged page of plays."""
    player, page = _sync_target(request)
    if not player or not page:
        logger.warning('⚠️ Rejected plays chunk sync')
        return JsonResponse({'error': 'Unknown player or page out of range.'}, status=400)
    result = save_staged_chunk(player, page)
    if result is None:
        logger.warning(f'⚠️ Plays chunk sync expired: username={player.username}, page={page}')
        return JsonResponse(
            {'error': f'Page {page} expired before it was saved. Sync again.'}, status=410
        )
    logger.info(
        f'🎲 Plays chunk synced: username={player.username}, page={page}, '
        f'done={result["done"]}, finished={result["finished"]}'
    )
    return JsonResponse(result)


def plays_result_view(request: WSGIRequest, username: str):
    """What a player should play next."""
    player = get_object_or_404(Player, username=username.lower())
    ctx = {
        'nav': 'plays',
        'player': player,
        'top_k': TOP_K,
        **player_report(player),
    }
    logger.info(f'🎲 Rendering plays result: username={player.username}')
    return TemplateResponse(request, 'main/plays_result.html', ctx)


class ListingListView(SingleTableView, FilterMixin):
    model = Listing
    ordering = ['-in_stock']
    filterset_class = ListingFilter
    table_class = ListingTable
    template_name = 'main/list.html'
    paginate_by = 50

    def get_queryset(self):
        """Get query."""
        queryset = super().get_queryset()
        queryset = queryset.exclude(
            category__in=[
                CATEGORY_CARD_GAME,
                CATEGORY_TABLETOP,
                CATEGORY_RPG,
                CATEGORY_ACCESSORIES,
                CATEGORY_OTHER,
            ]
        )
        self.filterset = self.filterset_class(self.request.GET, queryset=queryset)
        return self.filterset.qs

    def get_context_data(self, **kwargs):
        """Get context."""
        context = super().get_context_data(**kwargs)
        context['filtering'] = self.filterset
        context['facet'] = 'listings'
        context['nav'] = 'listings'
        return context


class ListingDetailView(DetailView):
    model = Listing
    queryset = Listing.objects.select_related('shop', 'game')
    template_name = 'main/listing_detail.html'
    context_object_name = 'listing'

    def get_context_data(self, **kwargs):
        """Get context."""
        context = super().get_context_data(**kwargs)
        context['nav'] = 'listings'
        listing = self.object
        # price history graph
        if prices_fig := get_listing_prices_graph(listing):
            context['prices_graph'] = prices_fig.to_html(full_html=False, config=PLOTLY_CONFIG)
        # other listings for the same game
        if listing.game:
            context['sibling_listings'] = (
                listing.game.listings.filter(in_stock=True)
                .exclude(pk=listing.pk)
                .select_related('shop')
                .order_by('price')[:5]
            )
        # other sleeve listings that fit the exact same card size
        if listing.sleeve_width is not None and listing.sleeve_height is not None:
            context['same_size_sleeves'] = list_same_size_sleeve_listings(listing)
        return context


class ShopListView(SingleTableView, FilterMixin):
    model = Shop
    ordering = ['name']
    filterset_class = ShopFilter
    table_class = ShopTable
    template_name = 'main/list.html'
    paginate_by = 50

    def get_queryset(self):
        """Get query."""
        open_shop_names = [k for k, v in shop_enabled.items() if v]
        queryset = super().get_queryset()
        queryset = queryset.filter(name__in=open_shop_names)
        self.filterset = self.filterset_class(self.request.GET, queryset=queryset)
        return self.filterset.qs

    def get_context_data(self, **kwargs):
        """Get context."""
        context = super().get_context_data(**kwargs)
        context['filtering'] = self.filterset
        context['facet'] = 'shops'
        context['nav'] = 'shops'
        return context


class ShopDetailView(DetailView):
    model = Shop
    template_name = 'main/shop-detail.html'
    context_object_name = 'shop'

    def get_context_data(self, **kwargs):
        """Get context."""
        context = super().get_context_data(**kwargs)
        context['nav'] = 'shops'
        context['unique'] = list_expensive_unique_by_shop(self.object)
        context['last_scrape'] = get_last_scrape(self.object)

        inflation_graph = shop_price_index_graph(self.object)
        context['inflation_graph'] = inflation_graph.to_html(full_html=False, config=PLOTLY_CONFIG)
        return context


class GameListView(SingleTableView, FilterMixin):
    model = Game
    ordering = ['rank', '-shop_saving', '-shop_in_stock']
    filterset_class = GameFilter
    table_class = GameTable
    template_name = 'main/list.html'
    paginate_by = 50

    def get_queryset(self):
        """Get query."""
        queryset = super().get_queryset()
        queryset = queryset.exclude(
            listings__category__in=[
                CATEGORY_CARD_GAME,
                CATEGORY_TABLETOP,
                CATEGORY_RPG,
                CATEGORY_ACCESSORIES,
                CATEGORY_OTHER,
            ]
        )
        self.filterset = self.filterset_class(self.request.GET, queryset=queryset)
        return self.filterset.qs

    def get_context_data(self, **kwargs):
        """Get context."""
        context = super().get_context_data(**kwargs)
        context['filtering'] = self.filterset
        context['facet'] = 'games'
        context['nav'] = 'games'
        return context


class GameDetailView(DetailView):
    model = Game
    queryset = Game.objects.prefetch_related('listings')
    template_name = 'main/game-detail.html'
    context_object_name = 'game'

    def get_context_data(self, **kwargs):
        """Get context."""
        ctx = super().get_context_data(**kwargs)
        # Materialised: the sheet reads the ends of this list to decide whether
        # the in-stock and out-of-stock rosters are empty.
        listings = list(ctx['game'].listings.select_related('shop').order_by('-in_stock', 'price'))
        # In stock stays cheapest-first; the out-of-stock tail is re-ordered by
        # when each shop lost it, so the freshest absence sits at the top.
        in_stock = [listing for listing in listings if listing.in_stock]
        out_of_stock = sort_out_of_stock_listings(
            [listing for listing in listings if not listing.in_stock]
        )
        ctx['listings'] = in_stock + out_of_stock
        # game.scraped_at is when its BGG details (description, rank, ...) were
        # last fetched, not when any shop last priced it — so the "last scraped"
        # date shown on the page is the most recent listing scrape instead.
        ctx['last_scraped_at'] = max(
            (listing.scraped_at for listing in ctx['listings']), default=None
        )
        # Prices graph is loaded lazily via htmx — see game-prices-graph URL.
        ctx['nav'] = 'games'
        # Add current timestamp to context to ensure cache busting
        ctx['current_timestamp'] = timezone.now().timestamp()
        return ctx


def game_prices_graph_view(request: WSGIRequest, pk: int):
    """Return the game prices graph fragment for the requested period."""
    period = request.GET.get('period', 'recent')
    if period not in ('recent', 'max'):
        period = 'recent'
    game = get_object_or_404(Game, pk=pk)
    prices_fig = get_game_prices_graph(game, period=period)
    ctx = {
        'game': game,
        'prices_graph': (
            prices_fig.to_html(full_html=False, config=PLOTLY_CONFIG) if prices_fig else None
        ),
        'prices_period': period,
        # A blank track keeps the height plotly gave it; a real one is sized by
        # how many shop entries its key has to print.
        'track_heights': (
            series_track_heights(legend_entries(prices_fig))
            if prices_fig and prices_fig.data
            else None
        ),
    }
    return TemplateResponse(request, 'main/snippet_game_prices_graph.html', ctx)


class CardListView(SingleTableView, FilterMixin):
    """The card games roster, one card game line at a time.

    The line is the outermost filter: search, stock and column sorts all work
    inside it. `/card/` opens on the default line, `/card/<line>/` on the one
    named, and the sheet remembers the last line picked in the browser.
    """

    model = Listing
    ordering = ['-in_stock', '-bgg_looked_at', '-updated_at', '-created_at']
    filterset_class = ListingFilter
    table_class = ListingTable
    template_name = 'main/card_list.html'
    paginate_by = 50

    def get_queryset(self):
        """Card game listings of the line on the sheet, before search and sort."""
        slug = self.kwargs.get('line')
        self.card_line = CARD_LINES_BY_SLUG.get(slug) if slug else DEFAULT_CARD_LINE
        if self.card_line is None:
            logger.warning(f'⚠️ Unknown card game line: line={slug!r}')
            raise Http404(f'No card game line {slug!r}')
        queryset = super().get_queryset()
        queryset = queryset.filter(category=CATEGORY_CARD_GAME).filter(self.card_line.match)
        self.filterset = self.filterset_class(self.request.GET, queryset=queryset)
        logger.info(f'🃏 Listing card games: line={self.card_line.slug}, picked={bool(slug)}')
        return self.filterset.qs

    def get_context_data(self, **kwargs):
        """Get context."""
        context = super().get_context_data(**kwargs)
        context['filtering'] = self.filterset
        context['facet'] = 'Card Games'
        context['nav'] = 'card'
        context['card_line'] = self.card_line
        context['card_line_groups'] = CARD_LINE_GROUPS
        # Only a line named in the address is remembered; the bare sheet sends the
        # browser on to the line it remembers instead.
        context['card_line_picked'] = 'line' in self.kwargs
        context['card_line_urls'] = {
            line.slug: reverse('card-line-list', args=[line.slug]) for line in CARD_LINES
        }
        logger.info(
            f'🃏 Rendering card games: line={self.card_line.slug}, '
            f'records={context["table"].paginator.count}'
        )
        return context


class TabletopListView(SingleTableView, FilterMixin):
    model = Listing
    ordering = ['-in_stock', '-bgg_looked_at', '-updated_at', '-created_at']
    filterset_class = ListingFilter
    table_class = ListingTable
    template_name = 'main/list.html'
    paginate_by = 50

    def get_queryset(self):
        """Get query."""
        queryset = super().get_queryset()
        queryset = queryset.filter(category=CATEGORY_TABLETOP)
        self.filterset = self.filterset_class(self.request.GET, queryset=queryset)
        return self.filterset.qs

    def get_context_data(self, **kwargs):
        """Get context."""
        context = super().get_context_data(**kwargs)
        context['filtering'] = self.filterset
        context['facet'] = 'Tabletop'
        context['nav'] = 'tabletop'
        return context


class RpgListView(SingleTableView, FilterMixin):
    model = Listing
    ordering = ['-in_stock', '-bgg_looked_at', '-updated_at', '-created_at']
    filterset_class = ListingFilter
    table_class = ListingTable
    template_name = 'main/list.html'
    paginate_by = 50

    def get_queryset(self):
        """Get query."""
        queryset = super().get_queryset()
        queryset = queryset.filter(category=CATEGORY_RPG)
        self.filterset = self.filterset_class(self.request.GET, queryset=queryset)
        return self.filterset.qs

    def get_context_data(self, **kwargs):
        """Get context."""
        context = super().get_context_data(**kwargs)
        context['filtering'] = self.filterset
        context['facet'] = 'RPG'
        context['nav'] = 'rpg'
        return context


class AccessoriesListView(SingleTableView, FilterMixin):
    model = Listing
    ordering = ['-in_stock', '-bgg_looked_at', '-updated_at', '-created_at']
    filterset_class = ListingFilter
    table_class = ListingTable
    template_name = 'main/list.html'
    paginate_by = 50

    def get_queryset(self):
        """Get query."""
        queryset = super().get_queryset()
        queryset = queryset.filter(category=CATEGORY_ACCESSORIES)
        self.filterset = self.filterset_class(self.request.GET, queryset=queryset)
        return self.filterset.qs

    def get_context_data(self, **kwargs):
        """Get context."""
        context = super().get_context_data(**kwargs)
        context['filtering'] = self.filterset
        context['facet'] = 'accessories'
        context['nav'] = 'accessories'
        return context


class SleeveListView(SingleTableView):
    """Every sleeve whose card size is known, on one sheet.

    There is no search field here: the visitor has a card to fit, not a name to
    look up, and the fit instrument ranks the whole sheet in the browser. That
    only works if the whole sheet is present, so this roster is not paginated.
    """

    model = Listing
    table_class = SleeveTable
    template_name = 'main/sleeves.html'
    table_pagination = False

    def get_queryset(self):
        """Get query."""
        return list_sleeve_listings()

    def get_context_data(self, **kwargs):
        """Get context."""
        context = super().get_context_data(**kwargs)
        context['facet'] = 'sleeves'
        context['nav'] = 'sleeves'
        return context


class OtherListView(SingleTableView, FilterMixin):
    model = Listing
    ordering = ['-in_stock', '-bgg_looked_at', '-updated_at', '-created_at']
    filterset_class = ListingFilter
    table_class = ListingTable
    template_name = 'main/list.html'
    paginate_by = 50

    def get_queryset(self):
        """Get query."""
        queryset = super().get_queryset()
        queryset = queryset.filter(category=CATEGORY_OTHER)
        self.filterset = self.filterset_class(self.request.GET, queryset=queryset)
        return self.filterset.qs

    def get_context_data(self, **kwargs):
        """Get context."""
        context = super().get_context_data(**kwargs)
        context['filtering'] = self.filterset
        context['facet'] = 'Other'
        context['nav'] = 'other'
        return context
