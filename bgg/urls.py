from django.conf import settings
from django.contrib import admin
from django.urls import path
from django.views.decorators.cache import cache_page

from main import views

urlpatterns = [
    path('admin/', admin.site.urls),
    path('', cache_page(settings.VIEW_CACHE)(views.home_view), name='home'),
    path('about/', cache_page(settings.VIEW_CACHE)(views.about_view), name='about'),
    path(
        'second-hand-market/',
        cache_page(settings.VIEW_CACHE)(views.second_hand_market_view),
        name='second-hand-market',
    ),
    # Never cached: the pin list is per browser, so every visitor would get
    # their own entry and evict the sheets everyone shares.
    path('pinned/', views.pinned_games_view, name='pinned-games'),
    # Never cached: a sync writes, and the results change with every sync.
    path('plays/', views.plays_view, name='plays'),
    path('plays/check/', views.plays_check_view, name='plays-check'),
    path(
        'plays/sync/collection/',
        views.plays_sync_collection_view,
        name='plays-sync-collection',
    ),
    path('plays/sync/page/', views.plays_sync_page_view, name='plays-sync-page'),
    path('plays/sync/chunk/', views.plays_sync_chunk_view, name='plays-sync-chunk'),
    path('plays/player/<str:username>/', views.plays_result_view, name='plays-result'),
    path(
        'listings/',
        cache_page(settings.VIEW_CACHE)(views.ListingListView.as_view()),
        name='listing-list',
    ),
    path(
        'listing/<int:pk>/',
        cache_page(settings.VIEW_CACHE)(views.ListingDetailView.as_view()),
        name='listing-detail',
    ),
    path(
        'listing/<int:pk>/<slug:slug>/',
        cache_page(settings.VIEW_CACHE)(views.ListingDetailView.as_view()),
        name='listing-detail-slug',
    ),
    path('shops/', cache_page(settings.VIEW_CACHE)(views.ShopListView.as_view()), name='shop-list'),
    path(
        'shop/<int:pk>/',
        cache_page(settings.VIEW_CACHE)(views.ShopDetailView.as_view()),
        name='shop-detail',
    ),
    path(
        'shop/<int:pk>/<slug:slug>/',
        cache_page(settings.VIEW_CACHE)(views.ShopDetailView.as_view()),
        name='shop-detail-slug',
    ),
    path('games/', cache_page(settings.VIEW_CACHE)(views.GameListView.as_view()), name='game-list'),
    path(
        'game/<int:pk>/prices-graph/',
        views.game_prices_graph_view,
        name='game-prices-graph',
    ),
    path(
        'game/<int:pk>/',
        cache_page(settings.VIEW_CACHE)(views.GameDetailView.as_view()),
        name='game-detail',
    ),
    path(
        'game/<int:pk>/<slug:slug>/',
        cache_page(settings.VIEW_CACHE)(views.GameDetailView.as_view()),
        name='game-detail-slug',
    ),
    path(
        'card/',
        cache_page(settings.VIEW_CACHE)(views.CardListView.as_view()),
        name='card-list',
    ),
    path(
        'card/<slug:line>/',
        cache_page(settings.VIEW_CACHE)(views.CardListView.as_view()),
        name='card-line-list',
    ),
    path(
        'tabletop/',
        cache_page(settings.VIEW_CACHE)(views.TabletopListView.as_view()),
        name='tabletop-list',
    ),
    path(
        'rpg/',
        cache_page(settings.VIEW_CACHE)(views.RpgListView.as_view()),
        name='rpg-list',
    ),
    path(
        'accessories/',
        cache_page(settings.VIEW_CACHE)(views.AccessoriesListView.as_view()),
        name='accessories-list',
    ),
    path(
        'sleeves/',
        cache_page(settings.VIEW_CACHE)(views.SleeveListView.as_view()),
        name='sleeve-list',
    ),
    path(
        'other/',
        cache_page(settings.VIEW_CACHE)(views.OtherListView.as_view()),
        name='other-list',
    ),
]
