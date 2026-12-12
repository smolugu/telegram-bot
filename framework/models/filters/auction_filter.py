from framework.models.auction.models.auction_progress import AuctionDirection
from framework.models.auction.models.auction_status import AuctionStatus

# def check_auction_status(
#     auction_status: AuctionStatus,
# ) -> bool:
#     state = auction_status.h7_status["state"]
#     direction = auction_status.h7_status["direction"]

def get_st_auction_progress_details(
    auction_engine,
    co_asset_auction_engine,
) -> bool:

    def is_auction_in_progress(auction):
        is_bullish_auction_in_progress = False
        is_bearish_auction_in_progress = False
        # reversal signs: anticipated_direction == neutral or reversal direction
        #                 confirmed_direction == reversal direction
        #                 previous_direction == opp to reversal direction
        if auction.confirmed_direction == AuctionDirection.BEARISH:
            print("bearish auction in progress")
            print("progress: ", auction.progress)
            print("objective: ", auction.current_objective)
            is_bullish_auction_in_progress = False
            is_bearish_auction_in_progress = True
        elif auction.confirmed_direction == AuctionDirection.BULLISH:
            print("bullish auction in progress")
            print("progress: ", auction.progress)
            print("objective: ", auction.current_objective)
            is_bullish_auction_in_progress = True
            is_bearish_auction_in_progress = False
        # elif auction.previous_direction == AuctionDirection.BULLISH and (auction.direction == AuctionDirection.BEARISH or auction.progress == 0.0):
        #     # initial signs of bearish auction progress, candidate direction is confirmation
        #     # price can still be at htf (auction.progress == 0) and bearish candidate confirmation
        #     # price can be below htf (auction.direction == AuctionDirection.BEARISH) at formation of bearish candidate
        #     is_bullish_auction_in_progress = False
        #     is_bearish_auction_in_progress = True
        # elif auction.previous_direction == AuctionDirection.BEARISH and (auction.direction == AuctionDirection.BULLISH or auction.progress == 0.0):
        #     # initial signs of bullish auction progress, candidate direction is confirmation
        #     is_bullish_auction_in_progress = True
        #     is_bearish_auction_in_progress = False
        return is_bullish_auction_in_progress, is_bearish_auction_in_progress
        
        
    is_bullish_auction_in_progress = False
    is_bearish_auction_in_progress = False
    # Primary asset auction completion
    print("1h")
    is_1h_bullish_auction_in_progress, is_1h_bearish_auction_in_progress = is_auction_in_progress(
        auction_engine.status.h1,
    )
    
    is_1h_bullish_co_asset_auction_in_progress, is_1h_bearish_co_asset_auction_in_progress = is_auction_in_progress(
        co_asset_auction_engine.status.h1,
    )
    
    print("1h bullish auction in progress: ", is_1h_bullish_auction_in_progress)
    
    print("1h bullish coasset auction in progress: ", is_1h_bullish_co_asset_auction_in_progress)
    
    is_bullish_auction_in_progress = (
        (is_1h_bullish_auction_in_progress) or 
        (is_1h_bullish_co_asset_auction_in_progress)
    )
    print("is_st_bullish_auction_in_progress: ", is_bullish_auction_in_progress)
    print("=================")
    print("1h bearish auction in progress: ", is_1h_bearish_auction_in_progress)
    
    print("1h bearish coasset auction in progress: ", is_1h_bearish_co_asset_auction_in_progress)
    
    is_bearish_auction_in_progress = (
        (is_1h_bearish_auction_in_progress)
        or (is_1h_bearish_co_asset_auction_in_progress)
    )
    print("is_st_bearish_auction_in_progress: ", is_bearish_auction_in_progress)
    
    return is_bullish_auction_in_progress, is_bearish_auction_in_progress

def get_auction_progress_details(
    auction_engine,
    co_asset_auction_engine,
) -> bool:

    def is_auction_in_progress(auction, tf):
        is_bullish_auction_in_progress = False
        is_bearish_auction_in_progress = False
        # reversal signs: anticipated_direction == neutral or reversal direction
        #                 confirmed_direction == reversal direction
        #                 previous_direction == opp to reversal direction
        if auction.confirmed_direction == AuctionDirection.BEARISH:
            is_bullish_auction_in_progress = False
            is_bearish_auction_in_progress = True
            print("tf, 101: ", tf, auction.current_objective, auction.continuation_objective)
            print("ad, 101: ", auction.anticipated_direction)
        elif auction.confirmed_direction == AuctionDirection.BULLISH:
            is_bullish_auction_in_progress = True
            is_bearish_auction_in_progress = False
            print("tf, 102: ", tf)
            print("ad, 102: ", auction.anticipated_direction)
        # elif auction.previous_direction == AuctionDirection.BULLISH and (auction.direction == AuctionDirection.BEARISH or auction.progress == 0.0):
        #     # initial signs of bearish auction progress, candidate direction is confirmation
        #     # price can still be at htf (auction.progress == 0) and bearish candidate confirmation
        #     # price can be below htf (auction.direction == AuctionDirection.BEARISH) at formation of bearish candidate
        #     is_bullish_auction_in_progress = False
        #     is_bearish_auction_in_progress = True
        #     print("tf, 103: ", tf)
        #     print("ad, 103: ", auction.anticipated_direction)
        # elif auction.previous_direction == AuctionDirection.BEARISH and (auction.direction == AuctionDirection.BULLISH or auction.progress == 0.0):
        #     # initial signs of bullish auction progress, candidate direction is confirmation
        #     is_bullish_auction_in_progress = True
        #     is_bearish_auction_in_progress = False
        #     print("tf, 104: ", tf)
        #     print("ad, 104: ", auction.anticipated_direction)
        return is_bullish_auction_in_progress, is_bearish_auction_in_progress
        
        
    is_bullish_auction_in_progress = False
    is_bearish_auction_in_progress = False
    # Primary asset auction completion
    print("7h")
    is_7h_bullish_auction_in_progress, is_7h_bearish_auction_in_progress = is_auction_in_progress(
            auction_engine.status.h7, "7h"
        )
    print("4h")
    is_4h_bullish_auction_in_progress, is_4h_bearish_auction_in_progress = is_auction_in_progress(
            auction_engine.status.h4, "4h"
        )

    is_7h_bullish_co_asset_auction_in_progress, is_7h_bearish_co_asset_auction_in_progress = is_auction_in_progress(
            co_asset_auction_engine.status.h7, "7h"
        )
    print("4h")
    is_4h_bullish_co_asset_auction_in_progress, is_4h_bearish_co_asset_auction_in_progress = is_auction_in_progress(
            co_asset_auction_engine.status.h4, "4h"
        )
    print("7h bullish auction in progress: ", is_7h_bullish_auction_in_progress)
    print("4h bullish auction in progress: ", is_4h_bullish_auction_in_progress)
    print("7h bullish coasset auction in progress: ", is_7h_bullish_co_asset_auction_in_progress)
    print("4h bullish coasset auction in progress: ", is_4h_bullish_co_asset_auction_in_progress)
    is_bullish_auction_in_progress = (
        (is_7h_bullish_auction_in_progress 
        or is_4h_bullish_auction_in_progress) or 
        (is_7h_bullish_co_asset_auction_in_progress 
        or is_4h_bullish_co_asset_auction_in_progress)
    )
    print("is_bullish_auction_in_progress: ", is_bullish_auction_in_progress)
    print("=================")
    print("7h bearish auction in progress: ", is_7h_bearish_auction_in_progress)
    print("4h bearish...: ", is_4h_bearish_auction_in_progress)
    print("7h bearish coasset auction in progress: ", is_7h_bearish_co_asset_auction_in_progress)
    print("4h bearish coasset...: ", is_4h_bearish_co_asset_auction_in_progress)
    is_bearish_auction_in_progress = (
        (is_7h_bearish_auction_in_progress 
        or is_4h_bearish_auction_in_progress)
        or (is_7h_bearish_co_asset_auction_in_progress 
        or is_4h_bearish_co_asset_auction_in_progress)
    )
    print("is_bearish_auction_in_progress: ", is_bearish_auction_in_progress)
    
    return is_bullish_auction_in_progress, is_bearish_auction_in_progress

def check_auction_exhaustion(
    auction_engine,
    session_direction,
    candidate_side,
    co_asset_auction_engine,
    co_asset_session_direction,
    co_asset_candidate_side,
) -> tuple[bool, AuctionDirection, AuctionDirection]:

    def is_auction_complete(auction):
        print("anticipated_direction: ", auction.anticipated_direction)
        is_auction_complete = False
        auction_complete_direction = AuctionDirection.NEUTRAL
        auction_complete_timestamp = None
        if auction.anticipated_direction == AuctionDirection.NEUTRAL:
            is_auction_complete = True
            auction_complete_timestamp = auction.latest_htf_swept_timestamp
            if auction.previous_direction == AuctionDirection.BULLISH:
                auction_complete_direction = AuctionDirection.BULLISH
            elif auction.previous_direction == AuctionDirection.BEARISH:
                auction_complete_direction = AuctionDirection.BEARISH
        return is_auction_complete, auction_complete_direction, auction_complete_timestamp

    # Primary asset auction completion
    print("7h")
    is_7h_auction_complete, auction_complete_direction_7h, auction_complete_timestamp_7h = is_auction_complete(
        auction_engine.status.h7,
    )
    print("7h status: ", is_7h_auction_complete, auction_complete_direction_7h, auction_complete_timestamp_7h)

    print("4h")
    is_4h_auction_complete, auction_complete_direction_4h, auction_complete_timestamp_4h = is_auction_complete(
        auction_engine.status.h4,
    )
    print("4h status: ", is_4h_auction_complete, auction_complete_direction_4h, auction_complete_timestamp_4h)

    # Cross-asset auction completion
    print("7h co asset")
    is_co_asset_7h_auction_complete, auction_complete_direction_co_asset_7h, auction_complete_timestamp_co_asset_7h = is_auction_complete(
        co_asset_auction_engine.status.h7,
    )
    print("7h co asset status: ", is_co_asset_7h_auction_complete, auction_complete_direction_co_asset_7h, auction_complete_timestamp_co_asset_7h)

    print("4h co asset")
    is_co_asset_4h_auction_complete, auction_complete_direction_co_asset_4h, auction_complete_timestamp_co_asset_4h = is_auction_complete(
        co_asset_auction_engine.status.h4,
    )
    print("4h co asset status: ", is_co_asset_4h_auction_complete, auction_complete_direction_co_asset_4h, auction_complete_timestamp_co_asset_4h)
    completed_auctions = [
        (direction, timestamp)
        for is_complete, direction, timestamp in [
            (is_7h_auction_complete, auction_complete_direction_7h, auction_complete_timestamp_7h),
            (is_4h_auction_complete, auction_complete_direction_4h, auction_complete_timestamp_4h),
            (is_co_asset_7h_auction_complete, auction_complete_direction_co_asset_7h, auction_complete_timestamp_co_asset_7h),
            (is_co_asset_4h_auction_complete, auction_complete_direction_co_asset_4h, auction_complete_timestamp_co_asset_4h),
        ]
        if is_complete and timestamp is not None
    ]

    most_recent_complete_direction = (
        max(completed_auctions, key=lambda item: item[1])[0]
        if completed_auctions
        else AuctionDirection.NEUTRAL
    )
    all_auctions_complete = (
        is_7h_auction_complete
        and is_4h_auction_complete
        and is_co_asset_7h_auction_complete
        and is_co_asset_4h_auction_complete
    )
    next_anticipated_auction_direction = (
        AuctionDirection.BULLISH
        if most_recent_complete_direction == AuctionDirection.BEARISH
        else AuctionDirection.BEARISH
        if most_recent_complete_direction == AuctionDirection.BULLISH
        else AuctionDirection.NEUTRAL
    )

    return all_auctions_complete, most_recent_complete_direction, next_anticipated_auction_direction


def check_auction_status_old(
    auction_engine,
    session_direction,
    candidate_side,
    co_asset_auction_engine,
    co_asset_session_direction,
    co_asset_candidate_side,
) -> bool:

    def is_auction_complete(auction, session_direction, candidate_side):
        print("anticipated_direction: ", auction.anticipated_direction)
        if session_direction == "bullish":
            if auction.confirmed_direction == AuctionDirection.BEARISH:
                print("201")
                return True

            if (
                auction.previous_direction == AuctionDirection.BULLISH
                and auction.anticipated_direction == AuctionDirection.NEUTRAL
            ):
                print("202")
                return True
            print("hhh")

        elif session_direction == "bearish":
            if auction.confirmed_direction == AuctionDirection.BULLISH:
                print("203")
                return True

            if (
                auction.previous_direction == AuctionDirection.BEARISH
                and auction.anticipated_direction == AuctionDirection.NEUTRAL
            ):
                print("204")
                return True
            print("hhh 2")
            
        print("205")
        return False

    # Primary asset auction completion
    print("7h")
    is_7h_auction_complete = is_auction_complete(
        auction_engine.status.h7,
        session_direction,
        candidate_side,
    )
    print("7h status: ", is_7h_auction_complete)

    print("4h")
    is_4h_auction_complete = is_auction_complete(
        auction_engine.status.h4,
        session_direction,
        candidate_side,
    )
    print("4h status: ", is_4h_auction_complete)

    # Cross-asset auction completion
    print("7h co asset")
    is_co_asset_7h_auction_complete = is_auction_complete(
        co_asset_auction_engine.status.h7,
        co_asset_session_direction,
        co_asset_candidate_side,
    )
    print("7h co asset status: ", is_co_asset_7h_auction_complete)

    print("4h co asset")
    is_co_asset_4h_auction_complete = is_auction_complete(
        co_asset_auction_engine.status.h4,
        co_asset_session_direction,
        co_asset_candidate_side,
    )
    print("4h co asset status: ", is_co_asset_4h_auction_complete)

    return (
        is_7h_auction_complete
        and is_4h_auction_complete
        and is_co_asset_7h_auction_complete
        and is_co_asset_4h_auction_complete
    )

        


# def check_auction_status(
#     auction_engine, direction, co_asset_auction_engine, co_asset_direction
# ) -> bool:
#     is_auction_complete = False
#     is_co_asset_auction_complete = False
#     if auction_engine.status.h7_status["state"] == "at_htf" and auction_engine.status.h4_status == "at_htf":
#         print("x01")
#         if (
#             direction == "bullish" 
#             and auction_engine.status.h7_status["direction"] == AuctionDirection.BULLISH 
#             and auction_engine.status.h4_status["direction"] == AuctionDirection.BULLISH
#         ):
#             print("x02")
#             is_auction_complete = True
#         elif (
#             direction == "bearish" 
#             and auction_engine.status.h7_status["direction"] == AuctionDirection.BEARISH
#             and auction_engine.status.h4_status["direction"] == AuctionDirection.BEARISH
#         ):
#             print("x03")
#             is_auction_complete = True

#     if co_asset_auction_engine.status.h7_status["state"] == "at_htf" and co_asset_auction_engine.status.h4_status == "at_htf":
#         print("x04")
#         if (
#             co_asset_direction == "bullish" 
#             and co_asset_auction_engine.status.h7_status["direction"] == AuctionDirection.BULLISH 
#             and co_asset_auction_engine.status.h4_status["direction"] == AuctionDirection.BULLISH
#         ):
#             print("x05")
#             is_co_asset_auction_complete = True
#         elif (
#             co_asset_direction == "bearish" 
#             and co_asset_auction_engine.status.h7_status["direction"] == AuctionDirection.BEARISH
#             and co_asset_auction_engine.status.h4_status["direction"] == AuctionDirection.BEARISH
#         ):
#             print("x06")
#             is_co_asset_auction_complete = True
    

#     return is_auction_complete and is_co_asset_auction_complete



def get_auction_direction(
        auction_status: AuctionStatus,
) -> AuctionDirection:
    # print("auction status daily: ", auction_status.daily)
    # print("auction status daily: ", auction_status.h7)
    # print("auction status daily: ", auction_status.h4)
    # print("auction summary: ", auction_status.summary)
    if auction_status.active_direction == AuctionDirection.NEUTRAL:
        return auction_status.previous_direction
    else:
        return auction_status.active_direction

# used with ATR filter
def allowed_auction_direction(
    auction_status: AuctionStatus,
) -> AuctionDirection:
    """
    Determine the directional bias allowed for trade candidates.

    Priority:
        Daily > 7H > 4H

    If price is at HTF:
        Trade opposite to the auction that brought price
        to the HTF objective.

    If price is not at HTF:
        Trade in the direction of the confirmed auction
        toward its HTF objective.

    Returns:
        BULLISH
        BEARISH
        NEUTRAL
    """

    auctions = (
        auction_status.daily,
        auction_status.h7,
        auction_status.h4,
    )

    # ---------------------------------------------------------
    # 1. Price is AT HTF
    # ---------------------------------------------------------

    for auction in auctions:

        if not auction.at_htf:
            continue
        print("price is at htf")
        # return neutral for london session
        # return AuctionDirection.NEUTRAL
        
        # return opposite direction, assuming reversal from htf. the structure will decide if the
        # level is appropriate for reversal
        if auction.previous_direction == (
            AuctionDirection.BULLISH
        ):
            return AuctionDirection.BEARISH

        if auction.previous_direction == (
            AuctionDirection.BEARISH
        ):
            return AuctionDirection.BULLISH

        return AuctionDirection.NEUTRAL

    # ---------------------------------------------------------
    # 2. Price is NOT at HTF
    #
    # Follow the highest-priority confirmed auction.
    # ---------------------------------------------------------
    print("price is not at htf")
    for auction in auctions:
        default_direction = AuctionDirection.NEUTRAL
        if not auction.confirmed:
            print("auction direction is not confirmed")
            if default_direction == AuctionDirection.NEUTRAL:
                default_direction = auction.direction
            continue
        print("auction confirmed direction: ", auction.confirmed_direction)
        if auction.confirmed_direction == (
            AuctionDirection.BULLISH
        ):
            return AuctionDirection.BULLISH

        if auction.confirmed_direction == (
            AuctionDirection.BEARISH
        ):
            return AuctionDirection.BEARISH

    # ---------------------------------------------------------
    # 3. default direction - no confirmed auction but direction is present
    # ---------------------------------------------------------
    print("Auction direction is default_direction")
    return AuctionDirection.NEUTRAL
    # return default_direction