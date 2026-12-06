class ScoringRoomError(Exception):
    """Base error for the scoring room."""


class ParseError(ScoringRoomError):
    pass


class DeclarationError(ScoringRoomError):
    pass


class MarketError(ScoringRoomError):
    pass


class ReviewError(ScoringRoomError):
    pass


class StorageError(ScoringRoomError):
    pass
