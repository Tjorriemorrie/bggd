import logging

from django.db.models import (
    Count,
    ExpressionWrapper,
    F,
    FloatField,
    OrderBy,
    OuterRef,
    Q,
    Subquery,
    Value,
)
from django.db.models.functions import Concat
from django.template.defaultfilters import floatformat
from django.utils.html import format_html
from django_tables2 import Column, tables

from main.constants import SCRAPE_OK
from main.models import Game, Listing, Scrapelog, Shop
from main.selectors import get_last_scrape
from main.templatetags.fmt import discount, price, round_price

logger = logging.getLogger(__name__)


def _mark(value: bool, yes: str, no: str):
    """Render a boolean cell as a drawn mark that also carries its name."""
    label = yes if value else no
    return format_html(
        '<span class="mark mark-{}" title="{}">'
        '<i class="bi bi-{}" aria-hidden="true"></i>'
        '<span class="sr-only">{}</span></span>',
        'yes' if value else 'no',
        label,
        'check-lg' if value else 'x-lg',
        label,
    )


class ListingTable(tables.Table):
    img = Column(verbose_name='', attrs={'td': {'class': 'roster-cell-art'}})
    name = Column(
        verbose_name='Name',
        attrs={
            'td': {'class': lambda record: 'roster-out' if not record.in_stock else ''},
        },
    )
    price = Column(
        verbose_name='Price (R)',
        initial_sort_descending=True,
        attrs={'td': {'class': 'roster-price'}},
    )
    discount = Column(
        verbose_name='Vs average (R)',
        empty_values=(),
        initial_sort_descending=True,
        attrs={'td': {'class': 'roster-num'}},
    )
    # In-stock listings lead the sheet under every sort (see _handle_ordering),
    # so sorting on stock itself would change nothing.
    in_stock = Column(
        verbose_name='Stock',
        empty_values=(),
        orderable=False,
        attrs={'th': {'class': 'roster-mark'}, 'td': {'class': 'roster-mark'}},
    )
    is_new = Column(
        verbose_name='New',
        empty_values=(),
        attrs={'th': {'class': 'roster-mark'}, 'td': {'class': 'roster-mark'}},
    )

    class Meta:
        model = Listing
        fields = (
            'img',
            'name',
            'shop',
            'price',
            'discount',
            'in_stock',
            'is_new',
        )
        template_name = 'main/table_list.html'
        attrs = {'class': 'roster roster-listings'}

    def __getattr__(self, item):
        """Handle ordering in one function."""
        if item.startswith('order_'):
            field_name = item.replace('order_', '')
            return lambda queryset, is_descending: self._handle_ordering(
                field_name, queryset, is_descending
            )
        else:
            raise AttributeError(f"'{self.__class__.__name__}' object has no attribute '{item}'")

    def _handle_ordering(self, field_name, queryset, is_descending):
        """Order on the column asked for, within in-stock first, then sold out."""
        str_field_name = f'-{field_name}' if is_descending else field_name
        # Stock leads whatever column is sorted, so a visitor never pages past sold-out
        # listings to reach one they can buy; discount and price break the ties.
        required_ordering = ['-in_stock', str_field_name] + [
            default_field
            for default_field in ['-discount', '-price']
            if default_field not in (field_name, f'-{field_name}')
        ]

        created_ordering = []
        for req_field_name in required_ordering:
            is_desc = req_field_name.startswith('-')
            fn = req_field_name.lstrip('-')
            if fn == 'discount':
                discount_expr = ExpressionWrapper(
                    F('game__shop_mean') - F('price'), output_field=FloatField()
                )
                queryset = queryset.annotate(discount=discount_expr)
            # Create the new order field
            order_field = F(fn).desc(nulls_last=True) if is_desc else F(fn).asc(nulls_last=True)
            created_ordering.append(order_field)

        queryset = queryset.order_by(*created_ordering)
        logger.info(f'📋 Sorted listings, in stock first: ordering={required_ordering}')
        return queryset, True

    def render_img(self, value: str, record: Listing):
        """Render image."""
        if not value:
            return format_html(
                '<a href="{}" class="roster-art art-blank">No art</a>',
                record.get_absolute_url(),
            )
        oos = 'out-of-stock-img' if not record.in_stock else ''
        return format_html(
            '<a href="{}" class="roster-art"><img src="{}" class="{}" loading="lazy" alt=""/></a>',
            record.get_absolute_url(),
            value,
            oos,
        )

    def render_name(self, record: Listing):
        """Render name."""
        if record.game:
            return format_html(
                '<a href="{}">{}</a>'
                '<a href="{}" class="roster-ext" aria-label="Game sheet">'
                '<i class="bi bi-puzzle"></i></a>',
                record.get_absolute_url(),
                record.name,
                record.game.get_absolute_url(),
            )
        return format_html('<a href="{}">{}</a>', record.get_absolute_url(), record.name)

    def render_shop(self, record: Listing):
        """Render shop."""
        return format_html(
            '<a href="{}">{}</a>'
            '<a href="{}" target="_blank" rel="noopener" class="roster-ext" '
            'aria-label="Open at {}"><i class="bi bi-box-arrow-up-right"></i></a>',
            record.shop.get_absolute_url(),
            record.shop.name,
            record.url,
            record.shop.name,
        )

    def render_price(self, record: Listing):
        """Render price."""
        return price(record, show_currency=False)

    def render_discount(self, record: Listing):
        """Render price with filter."""
        return discount(record, show_currency=False)

    def render_in_stock(self, record: Listing):
        """Render stock state as a named mark."""
        return _mark(record.in_stock, 'In stock', 'Out of stock')

    def render_is_new(self, record: Listing):
        """Render condition as a named mark."""
        return _mark(record.is_new, 'New', 'Pre-owned')


class SleeveTable(ListingTable):
    """The sleeve roster: the listing columns, plus the card size the sleeve fits.

    Sold-out sleeves are printed below the ones a visitor can buy, struck out, and
    priced at what the shop last asked before they ran out.
    """

    sleeve_width = Column(verbose_name='Width (mm)', attrs={'td': {'class': 'roster-num'}})
    sleeve_height = Column(verbose_name='Height (mm)', attrs={'td': {'class': 'roster-num'}})
    # Sorted on the price the cell shows, so the sold-out block sorts on its last price.
    # A sold-out listing's own price is null, which must still reach render_price.
    price = Column(
        verbose_name='Price (R)',
        order_by=('last_price',),
        empty_values=(),
        initial_sort_descending=True,
        attrs={'td': {'class': 'roster-price'}},
    )

    class Meta(ListingTable.Meta):
        fields = (
            'img',
            'name',
            'shop',
            'sleeve_width',
            'sleeve_height',
            'price',
        )
        # Discount and condition are printed against a game's market average, and
        # a sleeve has no game, so they would rule an empty column down the sheet.
        # Stock needs no column: a sold-out row is struck out and sits at the bottom.
        exclude = ('discount', 'is_new', 'in_stock')
        # Declared here rather than read off the queryset, whose leading sold-out
        # term matches no column, so the sorted columns still carry their arrows.
        order_by = ('sleeve_width', 'sleeve_height', 'price')
        attrs = {'class': 'roster roster-sleeves'}
        # The card size rides on the row itself so the fit instrument can rank
        # the sheet in the browser without asking the server again.
        row_attrs = {
            'class': lambda record: None if record.in_stock else 'sleeve-out',
            'data-width': lambda record: record.sleeve_width,
            'data-height': lambda record: record.sleeve_height,
        }

    @property
    def order_by(self):
        """Return the ordering the sheet is printed in."""
        return tables.Table.order_by.fget(self)

    @order_by.setter
    def order_by(self, value):
        """Sort on the columns asked for, but always keep sold-out sleeves at the bottom.

        There is no stock column to sort on, so the sold-out term is put in front
        of the ordering the columns produced, straight on the queryset.
        """
        tables.Table.order_by.fset(self, value)
        if not self.order_by:
            logger.info(f'🧦 Kept sleeve sheet order: requested={value}')
            return
        queryset = self.data.data
        self.data.data = queryset.order_by('-in_stock', *queryset.query.order_by)
        logger.info(f'🧦 Sorted sleeve sheet, sold out last: applied={self.order_by}')

    def __getattr__(self, item):
        """Order on the columns themselves.

        The listing roster routes every column through one ordering function
        that rewrites the whole clause, so of three sized columns only the last
        one would be left standing. These are plain model fields, and the
        default path applies them together, in order.
        """
        raise AttributeError(f"'{self.__class__.__name__}' object has no attribute '{item}'")

    def render_sleeve_width(self, value: float):
        """Render a millimetre figure without a trailing zero."""
        return floatformat(value, -1)

    def render_sleeve_height(self, value: float):
        """Render a millimetre figure without a trailing zero."""
        return floatformat(value, -1)

    def render_price(self, record: Listing):
        """Render today's price, or for a sold-out sleeve the last price it was in stock at."""
        if record.in_stock or record.last_price is None:
            return price(record, show_currency=False)
        return format_html('<span class="price">{}</span>', f'{round_price(record.last_price):.0f}')


class ShopTable(tables.Table):
    new_cnt = Column(
        verbose_name='New items',
        empty_values=(),
        initial_sort_descending=True,
        attrs={'td': {'class': 'roster-num'}},
    )
    second_cnt = Column(
        verbose_name='Pre-owned',
        empty_values=(),
        initial_sort_descending=True,
        attrs={'td': {'class': 'roster-num'}},
    )
    scraped = Column(
        verbose_name='Last scrape',
        empty_values=(),
        initial_sort_descending=True,
        attrs={'td': {'class': 'roster-num'}},
    )

    class Meta:
        model = Shop
        fields = (
            'name',
            'new_cnt',
            'second_cnt',
            'scraped',
        )
        template_name = 'main/table_list.html'
        attrs = {'class': 'roster roster-shops'}

    def render_name(self, record: Shop):
        """Render name."""
        return format_html('<a href="{}">{}</a>', record.get_absolute_url(), record.name)

    def order_new_cnt(self, queryset, is_descending):
        """Order listings count."""
        queryset = queryset.annotate(new_cnt=Count('listings', filter=Q(listings__is_new=True)))
        ordering = '-new_cnt' if is_descending else 'new_cnt'
        return queryset.order_by(ordering), True

    def render_new_cnt(self, record: Shop):
        """Show number of listings."""
        return record.listings.filter(is_new=True).count()

    def order_second_cnt(self, queryset, is_descending):
        """Order listings count."""
        queryset = queryset.annotate(second_cnt=Count('listings', filter=Q(listings__is_new=False)))
        ordering = '-second_cnt' if is_descending else 'second_cnt'
        return queryset.order_by(ordering), True

    def render_second_cnt(self, record: Shop):
        """Show number of listings."""
        return record.listings.filter(is_new=False).count()

    def order_scraped(self, queryset, is_descending):
        """Order based on last scrape."""
        # Subquery to find the latest successful scraped_at for each shop
        latest_scrape = (
            Scrapelog.objects.filter(
                target=Concat(Value('shop '), OuterRef('name')), outcome=SCRAPE_OK
            )
            .order_by('-scraped_at')
            .values('scraped_at')[:1]
        )

        # Annotate each shop with the latest scrape date from Scrapelog
        queryset = queryset.annotate(last_scraped_at=Subquery(latest_scrape))

        ordering = 'last_scraped_at' if not is_descending else '-last_scraped_at'
        logger.info(f'🏪 Ordered shops by last successful scrape: descending={is_descending}')
        return queryset.order_by(ordering), True

    def render_scraped(self, record: Shop):
        """Show last scraped date."""
        if scrapelog := get_last_scrape(record):
            return f'{scrapelog.scraped_at:%Y-%m-%d}'
        else:
            return ''


class GameTable(tables.Table):
    rank = Column(attrs={'td': {'class': 'roster-num'}})
    rating = Column(initial_sort_descending=True, attrs={'td': {'class': 'roster-num'}})
    img = Column(verbose_name='', empty_values=(), attrs={'td': {'class': 'roster-cell-art'}})
    year = Column(initial_sort_descending=True, attrs={'td': {'class': 'roster-num'}})
    shop_price = Column(
        verbose_name='Cheapest (R)',
        initial_sort_descending=True,
        attrs={'td': {'class': 'roster-price'}},
    )
    shop_saving = Column(
        verbose_name='Vs average (R)',
        initial_sort_descending=True,
        attrs={'td': {'class': 'roster-num'}},
    )
    shop_in_stock = Column(
        verbose_name='Shops',
        initial_sort_descending=True,
        attrs={'td': {'class': 'roster-num'}},
    )

    class Meta:
        model = Game
        fields = (
            'rank',
            'rating',
            'year',
            'img',
            'name',
            'shop_price',
            'shop_saving',
            'shop_in_stock',
        )
        template_name = 'main/table_list.html'
        attrs = {'class': 'roster roster-games'}

    def __getattr__(self, item):
        """Handle ordering in one function."""
        if item.startswith('order_'):
            field_name = item.replace('order_', '')
            return lambda queryset, is_descending: self._handle_ordering(
                field_name, queryset, is_descending
            )
        else:
            raise AttributeError(f"'{self.__class__.__name__}' object has no attribute '{item}'")

    def _handle_ordering(self, field_name, queryset, is_descending):
        """Handle ordering for all fields."""
        cleaned_ordering = []

        for order in queryset.query.order_by:
            # Check if order is an OrderBy object or a string
            if isinstance(order, OrderBy):
                # Compare the field name from OrderBy with the current field_name
                order_field_name = (
                    order.expression.name if hasattr(order.expression, 'name') else order.expression
                )
            else:
                # Remove '-' from string-based fields
                order_field_name = order.lstrip('-')

            # Only keep the orders that are not for the current field_name
            if order_field_name != field_name:
                cleaned_ordering.append(order)

        # Create the new order field
        order_field = (
            F(field_name).desc(nulls_last=True)
            if is_descending
            else F(field_name).asc(nulls_last=True)
        )

        # Prepend the new order field
        cleaned_ordering.insert(0, order_field)

        # Apply the new ordering
        queryset = queryset.order_by(*cleaned_ordering)

        return queryset, True

    def render_rating(self, value: float):
        """Render with floatformat."""
        return floatformat(value, 1)

    def render_img(self, record: Game):
        """Render img."""
        if not record.img:
            return format_html(
                '<a href="{}" class="roster-art art-blank">No art</a>',
                record.get_absolute_url(),
            )
        oos = 'out-of-stock-img' if not record.shop_in_stock else ''
        return format_html(
            '<a href="{}" class="roster-art"><img src="{}" class="{}" loading="lazy" alt=""/></a>',
            record.get_absolute_url(),
            record.img,
            oos,
        )

    def render_name(self, record: Game):
        """Render name."""
        oos = 'roster-out' if not record.shop_in_stock else ''
        return format_html(
            '<span class="{}"><a href="{}">{}</a></span>',
            oos,
            record.get_absolute_url(),
            record.name,
        )

    # def order_rank(self, queryset, is_descending):
    def order_shop_price(self, queryset, is_descending):
        """Order field with None values at the end."""
        order_field = (
            F('shop_price').desc(nulls_last=True)
            if is_descending
            else F('shop_price').asc(nulls_last=True)
        )
        queryset = queryset.order_by(order_field)
        return queryset, True

    def render_shop_price(self, record: Game):
        """Render price with filter."""
        price_txt = price(record, show_currency=False)
        return price_txt

    def render_shop_saving(self, record: Game):
        """Render price with filter."""
        return discount(record, show_currency=False)

    def render_shop_in_stock(self, record: Game):
        """Render number of shops."""
        cnt = record.listings.filter(in_stock=True).count()
        return cnt
