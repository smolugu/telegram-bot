from enum import Enum


class WeeklyBiasEnums(str, Enum):
    BULLISH = "bullish"
    BEARISH = "bearish"
    NEUTRAL_BULLISH = "neutral_bullish"
    NEUTRAL_BEARISH = "neutral_bearish"
    NEUTRAL = "neutral"

class AuctionPhaseEnums(str, Enum):
    WAITING = "waiting"
    EARLY_EXPANSION = "early expansion"
    MID_EXPANSION = "mid expansion"
    LATE_EXPANSION = "late expansion"
    DISTRIBUTION = "distribution"
    COMPLETE = "complete"

class MarketPhaseEnums(str, Enum):
    COMPRESSION = "waiting"
    DECOMPRESSION = "early expansion"
    BULLISH_EXPANSION = "bullish expansion"
    BEARISH_EXPANSION = "bearish expansion"
    

class StructurePhaseEnums(str, Enum):
    COMPRESSION = "compression"
    MIGRATION = "migration"
    EARLY_EXPANSION = "early expansion"
    
    

class GroupEnums(str, Enum):
    COMPRESSION = "compression"
    DECOMPRESSION = "decompression"
    ACCEPTANCE = "acceptance"
    REBALANCE = "rebalance"
    REINTEGRATION = "reintegration"
    VALUEFLIP = "value_flip"