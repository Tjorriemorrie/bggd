"""Card game lines: the sub-sheets of the card games roster, told apart by listing name."""

from dataclasses import dataclass

from django.db.models import Q

KIND_TCG = 'Trading card games'
KIND_LCG = 'Living card games'
KIND_DECKBUILDER = 'Deckbuilders'
CARD_KINDS = (KIND_TCG, KIND_LCG, KIND_DECKBUILDER)


def _named(*terms: str) -> Q:
    """Match a listing whose name holds any of the terms, case ignored."""
    match = Q()
    for term in terms:
        match |= Q(name__icontains=term)
    return match


@dataclass(frozen=True)
class CardLine:
    slug: str
    # Printed on the sub-nav, short enough that every line fits one desktop row.
    label: str
    name: str
    kind: str
    # Which listings filed as Card Game belong to the line, read from their names.
    match: Q


# Shops print a line's name in every product of it, so the name is enough to tell
# lines apart. Only Card Game listings are searched, so a term only has to tell one
# line from another, except where a board game shares the line's name: Arkham
# Horror (Third Edition) is a board game, its card game says so in the name.
CARD_LINES = (
    CardLine(
        'mtg',
        'Magic',
        'Magic: The Gathering',
        KIND_TCG,
        # Two sets some shops list without the game's name.
        _named('mtg', 'magic: the gathering', 'magic the gathering')
        | _named('murders at karlov manor', 'commander legends'),
    ),
    CardLine('pokemon', 'Pokémon', 'Pokémon', KIND_TCG, _named('pokemon', 'pokémon')),
    CardLine(
        'yu-gi-oh',
        'Yu-Gi-Oh!',
        'Yu-Gi-Oh!',
        KIND_TCG,
        _named('yu-gi-oh', 'yugioh') | Q(name__istartswith='ygo'),
    ),
    CardLine('one-piece', 'One Piece', 'One Piece Card Game', KIND_TCG, _named('one piece')),
    CardLine(
        'star-wars-unlimited',
        'Star Wars',
        'Star Wars: Unlimited',
        KIND_TCG,
        _named('star wars: unlimited', 'star wars unlimited'),
    ),
    CardLine(
        'dragon-ball',
        'Dragon Ball',
        'Dragon Ball Super Card Game',
        KIND_TCG,
        # "Super": the Dragon Ball Z games on the shelves are board games.
        _named('dragon ball super', 'dragonball super'),
    ),
    CardLine('digimon', 'Digimon', 'Digimon Card Game', KIND_TCG, _named('digimon')),
    CardLine(
        'arkham-horror',
        'Arkham',
        'Arkham Horror: The Card Game',
        KIND_LCG,
        _named('arkham horror') & _named('lcg', 'card game', 'living card'),
    ),
    CardLine(
        'marvel-champions',
        'Marvel',
        'Marvel Champions: The Card Game',
        KIND_LCG,
        # One shop spells it "Chapions".
        _named('marvel champions', 'marvel chapions'),
    ),
    CardLine(
        'lord-of-the-rings',
        'LotR',
        'The Lord of the Rings: The Card Game',
        KIND_LCG,
        # "card ga": one shop cuts the name off there. Rhosgobel: one shop names the
        # pack without the game.
        _named('lord of the rings', 'lotr') & _named('lcg', 'card ga')
        | _named('a journey to rhosgobel'),
    ),
    CardLine('star-realms', 'Star Realms', 'Star Realms', KIND_DECKBUILDER, _named('star realms')),
    CardLine('hero-realms', 'Hero Realms', 'Hero Realms', KIND_DECKBUILDER, _named('hero realms')),
)

# The sheet opens on this line until the visitor picks another.
DEFAULT_CARD_LINE = CARD_LINES[0]

CARD_LINES_BY_SLUG = {line.slug: line for line in CARD_LINES}

# The sub-nav prints the lines under their kind, in this order.
CARD_LINE_GROUPS = tuple(
    (kind, tuple(line for line in CARD_LINES if line.kind == kind)) for kind in CARD_KINDS
)
