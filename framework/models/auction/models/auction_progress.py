from dataclasses import dataclass, field
from typing import Optional

from framework.models.auction.models.auction_leg import AuctionLeg
from framework.models.auction.models.enums import AuctionDirection


@dataclass
class AuctionProgress:

    timeframe: str

    # ---------------------------------------------------------
    # Current anticipated auction
    # ---------------------------------------------------------

    origin = None
    current_objective = None

    progress: float = 0.0
    direction: AuctionDirection = (
        AuctionDirection.NEUTRAL
    )

    confirmed: bool = False

    confirmed_direction: AuctionDirection = (
        AuctionDirection.NEUTRAL
    )

    anticipated_direction: AuctionDirection = (
        AuctionDirection.NEUTRAL
    )

    # ---------------------------------------------------------
    # HTF state
    # ---------------------------------------------------------

    at_htf: bool = False
    at_htf_level = None
    latest_htf_swept = None
    latest_htf_swept_timestamp = None

    # Auction direction that brought price to HTF
    previous_direction: AuctionDirection = (
        AuctionDirection.NEUTRAL
    )

    previous_origin = None
    previous_objective = None

    completed: bool = False

    continuation_objective: object | None = None
    continuation_direction: AuctionDirection = AuctionDirection.NEUTRAL
    continuation_progress: float = 0.0
    continuation_confirmed: bool = False

    reversal_objective: object | None = None
    reversal_direction: AuctionDirection = AuctionDirection.NEUTRAL
    reversal_progress: float = 0.0
    reversal_confirmed: bool = False
    

    def summary(self) -> dict:
        return {
            "timeframe": self.timeframe,
            "progress": self.progress,
            "confirmed": self.confirmed,
            "confirmed_direction": self.confirmed_direction,
            "previous_direction": self.previous_direction,
            "anticipated_direction": self.anticipated_direction,
            "at_htf": self.at_htf,
            "at_htf_level": self.at_htf_level,
            "continuation_objective": self.continuation_objective,
            "reversal_objective": self.reversal_objective,
        }
