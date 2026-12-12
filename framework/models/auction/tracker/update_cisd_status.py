from datetime import timedelta

from framework.models.auction.models.enums import HTFCisdStatus
from data.models.candle import Candle
from framework.models.auction.models.htf_cisd import HTFCISD


def update_cisd_status(
    cisds: list[HTFCISD],
    ltf_candles: list[Candle],
    htf_candles: list[Candle],
) -> None:
    """
    Updates the status of every HTF CISD.

    LTF lifecycle:
        OPEN -> MITIGATED

    HTF lifecycle:
        MITIGATED -> RECLAIMED
        MITIGATED -> RCISD

    mitigation_time is the first LTF interaction time and is
    never overwritten by later HTF events.
    """

    if not cisds:
        return

    ltf_candles = sorted(
        ltf_candles,
        key=lambda c: c.timestamp,
    )

    htf_candles = sorted(
        htf_candles,
        key=lambda c: c.timestamp,
    )

    for cisd in cisds:

        # ---------------------------------------------------------
        # Confirmation time
        # ---------------------------------------------------------

        if cisd.timeframe == "1h":
            cisd_confirmation_time = (
                cisd.timestamp + timedelta(hours=1)
            )

        elif cisd.timeframe == "4h":
            cisd_confirmation_time = (
                cisd.timestamp + timedelta(hours=4)
            )

        elif cisd.timeframe == "7h":
            cisd_confirmation_time = (
                cisd.timestamp + timedelta(hours=7)
            )
        elif cisd.timeframe == "1d":
            cisd_confirmation_time = (
                cisd.timestamp + timedelta(days=1)
            )
        else:
            raise ValueError(
                f"Unsupported CISD timeframe: {cisd.timeframe}"
            )

        # =========================================================
        # LTF CISD MITIGATION
        # =========================================================

        if cisd.status == HTFCisdStatus.OPEN or cisd.status == HTFCisdStatus.MITIGATED:

            for i in range(1, len(ltf_candles)):

                previous_candle = ltf_candles[i - 1]
                candle = ltf_candles[i]

                if candle.timestamp <= cisd_confirmation_time:
                    continue

                # -------------------------------------------------
                # Bullish CISD
                # -------------------------------------------------

                if cisd.is_bullish:

                    # Previous candle must be completely above
                    # the CISD before the current candle enters it.
                    previous_above = previous_candle.low > cisd.upper
                    previous_interacted = (
                        previous_candle.low <= cisd.upper
                        and previous_candle.high >= cisd.lower
                    )

                    if previous_above or previous_interacted:

                        if candle.low <= cisd.upper:

                            cisd.status = HTFCisdStatus.MITIGATED
                            cisd.mitigation_time = candle.timestamp
                            cisd.is_swept = True
                            cisd.is_mitigated = True
                            break

                # -------------------------------------------------
                # Bearish CISD
                # -------------------------------------------------

                else:

                    # Previous candle must be completely below
                    # the CISD before the current candle enters it.
                    previous_below = previous_candle.high < cisd.lower
                    # Previous candle overlaps the CISD
                    previous_interacted = (
                        previous_candle.high >= cisd.lower
                        and previous_candle.low <= cisd.upper
                    )
                    
                    if previous_below or previous_interacted:

                        if candle.high >= cisd.lower:

                            cisd.status = HTFCisdStatus.MITIGATED
                            cisd.mitigation_time = candle.timestamp
                            cisd.is_swept = True
                            cisd.is_mitigated = True
                            break

        # =========================================================
        # HTF RECLAIM / RCISD
        # =========================================================

        if cisd.status not in (
            HTFCisdStatus.MITIGATED,
        ):
            continue
        
        if cisd.status == HTFCisdStatus.RCISD:
            continue

        for i in range(1, len(htf_candles)):

            previous_candle = htf_candles[i - 1]
            candle = htf_candles[i]

            if candle.timestamp < cisd_confirmation_time:
                continue

            # -----------------------------------------------------
            # Bullish CISD
            # -----------------------------------------------------

            if cisd.is_bullish:

                # Previous candle must be above the CISD lower
                # boundary before price crosses below it.
                previous_above = previous_candle.low > cisd.lower

                previous_interacted = (
                    previous_candle.low <= cisd.upper
                    and previous_candle.high >= cisd.lower
                )
                # if previous_candle.low > cisd.lower:
                if previous_above or previous_interacted:

                    # RCISD:
                    # Candle closes below the wick of the original
                    # CISD candle.
                    if candle.close < cisd.lower_wick:

                        cisd.status = HTFCisdStatus.RCISD
                        break

                    # Reclaimed:
                    # Candle closes below the CISD lower boundary.
                    elif candle.close < cisd.lower:

                        cisd.status = HTFCisdStatus.RECLAIMED
                        break

            # -----------------------------------------------------
            # Bearish CISD
            # -----------------------------------------------------

            else:

                # Previous candle must be below the CISD upper
                # boundary before price crosses above it.
                previous_below = previous_candle.high < cisd.upper

                previous_interacted = (
                    previous_candle.high >= cisd.lower
                    and previous_candle.low <= cisd.upper
                )
                # if previous_candle.high < cisd.upper:
                if previous_below or previous_interacted:

                    # RCISD:
                    # Candle closes above the wick of the original
                    # CISD candle.
                    if candle.close > cisd.upper_wick:

                        cisd.status = HTFCisdStatus.RCISD
                        break

                    # Reclaimed:
                    # Candle closes above the CISD upper boundary.
                    elif candle.close > cisd.upper:

                        cisd.status = HTFCisdStatus.RECLAIMED
                        break
