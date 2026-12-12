from datetime import timedelta

from framework.models.auction.models.enums import HTFViStatus

from data.models.candle import Candle
from framework.models.auction.models.htf_vi import HTFVolumeImbalance

def update_vi_status(
    vis: list[HTFVolumeImbalance],
    ltf_candles: list[Candle],
    htf_candles: list[Candle],
) -> None:
    """
    Updates the status of every HTF Volume Imbalance (VI).

    Bullish VI:

        OPEN
          |
          | price touches upper boundary
          v
        TOUCHED
          |
          | price enters the VI
          v
        PARTIAL
          |
          | price reaches lower boundary
          v
        MITIGATED
          |
          | HTF candle closes below lower boundary
          v
        RECLAIMED


    Bearish VI:

        OPEN
          |
          | price touches lower boundary
          v
        TOUCHED
          |
          | price enters the VI
          v
        PARTIAL
          |
          | price reaches upper boundary
          v
        MITIGATED
          |
          | HTF candle closes above upper boundary
          v
        RECLAIMED


    is_mitigated:
        True once price first interacts with the VI.

    mitigation_time:
        Timestamp of the FIRST interaction with the VI.
        It is never overwritten by subsequent interactions or reclaim.
    """

    if not vis:
        return

    # ---------------------------------------------------------
    # Ensure chronological order
    # ---------------------------------------------------------

    ltf_candles = sorted(
        ltf_candles,
        key=lambda c: c.timestamp,
    )

    htf_candles = sorted(
        htf_candles,
        key=lambda c: c.timestamp,
    )

    # =========================================================
    # LTF PROCESSING
    # =========================================================

    for vi in vis:

        # -----------------------------------------------------
        # Once reclaimed, lifecycle is complete.
        # -----------------------------------------------------

        # if vi.status == HTFViStatus.RECLAIMED or vi.status == HTFViStatus.MITIGATED:
        #     continue
        if vi.status == HTFViStatus.RECLAIMED:
            continue

        # -----------------------------------------------------
        # Determine VI confirmation time
        # -----------------------------------------------------

        if vi.timeframe == "1h":
            vi_confirmation_time = (
                vi.timestamp + timedelta(hours=1)
            )

        elif vi.timeframe == "4h":
            vi_confirmation_time = (
                vi.timestamp + timedelta(hours=4)
            )

        elif vi.timeframe == "7h":
            vi_confirmation_time = (
                vi.timestamp + timedelta(hours=7)
            )

        elif vi.timeframe == "1d":
            vi_confirmation_time = (
                vi.timestamp + timedelta(days=1)
            )

        else:
            raise ValueError(
                f"Unsupported VI timeframe: {vi.timeframe}"
            )

        # -----------------------------------------------------
        # Need previous candle to determine whether the current
        # candle is the first interaction with the VI.
        # -----------------------------------------------------

        for i in range(1, len(ltf_candles)):

            previous_candle = ltf_candles[i - 1]
            candle = ltf_candles[i]

            if candle.timestamp < vi_confirmation_time:
                continue

            # =================================================
            # BULLISH VI
            # =================================================

            if vi.is_bullish:

                # -------------------------------------------------
                # Previous candle completely ABOVE VI
                # -------------------------------------------------
                previous_above = previous_candle.low > vi.upper
                previous_interacted = (
                    previous_candle.low <= vi.upper
                    and previous_candle.high >= vi.lower
                )

                # if previous_candle.low >= vi.upper:
                if previous_above or previous_interacted:

                    # ---------------------------------------------
                    # Exact touch of upper boundary
                    # ---------------------------------------------

                    if candle.low == vi.upper:

                        # if not vi.is_mitigated:
                        #     vi.mitigation_time = candle.timestamp
                        vi.mitigation_time = candle.timestamp
                        vi.is_mitigated = True

                        vi.status = HTFViStatus.TOUCHED
                        vi.is_touched = True

                        continue

                    # ---------------------------------------------
                    # Price enters VI but does not reach lower
                    # boundary
                    # ---------------------------------------------

                    elif (
                        vi.lower < candle.low < vi.upper
                    ):

                        # if not vi.is_mitigated:
                        #     vi.mitigation_time = candle.timestamp
                        vi.mitigation_time = candle.timestamp
                        vi.is_mitigated = True

                        vi.status = HTFViStatus.PARTIAL
                        vi.is_touched = False
                        vi.is_swept = True

                        continue

                    # ---------------------------------------------
                    # Price reaches / passes lower boundary
                    # ---------------------------------------------

                    elif candle.low <= vi.lower:

                        # if not vi.is_mitigated:
                        #     vi.mitigation_time = candle.timestamp
                        vi.mitigation_time = candle.timestamp
                        vi.is_mitigated = True

                        vi.status = HTFViStatus.MITIGATED
                        vi.is_touched = False
                        vi.is_swept = True

                        continue

                # # -------------------------------------------------
                # # VI was already touched / partially entered.
                # # Allow it to progress to complete mitigation.
                # # -------------------------------------------------

                # if vi.status in (
                #     HTFViStatus.TOUCHED,
                #     HTFViStatus.PARTIAL,
                # ):

                #     # ---------------------------------------------
                #     # Reached lower boundary
                #     # ---------------------------------------------

                #     if candle.low <= vi.lower:

                #         vi.status = HTFViStatus.MITIGATED
                #         # if not vi.is_mitigated:
                #         #     vi.mitigation_time = candle.timestamp
                #         vi.mitigation_time = candle.timestamp
                #         vi.is_mitigated = True
                #         vi.is_touched = False
                #         vi.is_swept = True

                #         continue

                #     # ---------------------------------------------
                #     # Still inside VI
                #     # ---------------------------------------------

                #     if (
                #         vi.lower < candle.low < vi.upper
                #     ):

                #         vi.status = HTFViStatus.PARTIAL
                #         # if not vi.is_mitigated:
                #         #     vi.mitigation_time = candle.timestamp
                #         vi.mitigation_time = candle.timestamp
                #         vi.is_mitigated = True
                #         vi.is_touched = False
                #         vi.is_swept = True

            # =================================================
            # BEARISH VI
            # =================================================

            else:

                # -------------------------------------------------
                # Previous candle completely BELOW VI
                # -------------------------------------------------
                previous_below = previous_candle.high < vi.lower
                
                previous_interacted = (
                    previous_candle.high >= vi.lower
                    and previous_candle.low <= vi.upper
                )

                # if previous_candle.high <= vi.lower:
                if previous_below or previous_interacted:

                    # ---------------------------------------------
                    # Exact touch of lower boundary
                    # ---------------------------------------------

                    if candle.high == vi.lower:

                        # if not vi.is_mitigated:
                        #     vi.mitigation_time = candle.timestamp
                        vi.mitigation_time = candle.timestamp
                        vi.is_mitigated = True

                        vi.status = HTFViStatus.TOUCHED
                        vi.is_touched = True

                        continue

                    # ---------------------------------------------
                    # Price enters VI but does not reach upper
                    # boundary
                    # ---------------------------------------------

                    elif (
                        vi.lower < candle.high < vi.upper
                    ):

                        # if not vi.is_mitigated:
                        #     vi.mitigation_time = candle.timestamp
                        vi.mitigation_time = candle.timestamp
                        vi.is_mitigated = True

                        vi.status = HTFViStatus.PARTIAL
                        vi.is_touched = False
                        vi.is_swept = True

                        continue

                    # ---------------------------------------------
                    # Price reaches / passes upper boundary
                    # ---------------------------------------------

                    elif candle.high >= vi.upper:

                        # if not vi.is_mitigated:
                        #     vi.mitigation_time = candle.timestamp
                        vi.mitigation_time = candle.timestamp
                        vi.is_mitigated = True

                        vi.status = HTFViStatus.MITIGATED
                        vi.is_touched = False
                        vi.is_swept = True

                        continue

                # # -------------------------------------------------
                # # VI was already touched / partially entered.
                # # Allow it to progress to complete mitigation.
                # # -------------------------------------------------

                # if vi.status in (
                #     HTFViStatus.TOUCHED,
                #     HTFViStatus.PARTIAL,
                # ):

                #     # ---------------------------------------------
                #     # Reached upper boundary
                #     # ---------------------------------------------

                #     if candle.high >= vi.upper:

                #         vi.status = HTFViStatus.MITIGATED
                #         # if not vi.is_mitigated:
                #         #     vi.mitigation_time = candle.timestamp
                #         vi.mitigation_time = candle.timestamp
                #         vi.is_mitigated = True
                #         vi.is_touched = False
                #         vi.is_swept = True

                #         continue

                #     # ---------------------------------------------
                #     # Still inside VI
                #     # ---------------------------------------------

                #     if (
                #         vi.lower < candle.high < vi.upper
                #     ):

                #         vi.status = HTFViStatus.PARTIAL
                #         # if not vi.is_mitigated:
                #         #     vi.mitigation_time = candle.timestamp
                #         vi.mitigation_time = candle.timestamp
                #         vi.is_mitigated = True
                #         vi.is_touched = False
                #         vi.is_swept = True

    # =========================================================
    # HTF RECLAIM PROCESSING
    # =========================================================

    for vi in vis:

        # -----------------------------------------------------
        # Reclaim requires prior interaction with the VI.
        # -----------------------------------------------------

        if not vi.is_mitigated:
            continue

        # Already reclaimed
        if vi.status == HTFViStatus.RECLAIMED:
            continue

        # -----------------------------------------------------
        # Determine VI confirmation time
        # -----------------------------------------------------

        if vi.timeframe == "1h":
            vi_confirmation_time = (
                vi.timestamp + timedelta(hours=1)
            )

        elif vi.timeframe == "4h":
            vi_confirmation_time = (
                vi.timestamp + timedelta(hours=4)
            )

        elif vi.timeframe == "7h":
            vi_confirmation_time = (
                vi.timestamp + timedelta(hours=7)
            )

        elif vi.timeframe == "1d":
            vi_confirmation_time = (
                vi.timestamp + timedelta(days=1)
            )

        else:
            raise ValueError(
                f"Unsupported VI timeframe: {vi.timeframe}"
            )

        # -----------------------------------------------------
        # Look for first qualifying HTF reclaim
        # -----------------------------------------------------

        for candle in htf_candles:

            if candle.timestamp < vi_confirmation_time:
                continue

            # -------------------------------------------------
            # Bullish VI
            # -------------------------------------------------

            if vi.is_bullish:

                if (
                    candle.close <= vi.lower
                    and vi.status != HTFViStatus.RECLAIMED
                ):

                    vi.status = HTFViStatus.RECLAIMED
                    # if not vi.is_mitigated:
                    #     vi.mitigation_time = candle.timestamp
                    vi.mitigation_time = candle.timestamp
                    vi.is_mitigated = True
                    vi.is_touched = False

                    # mitigation_time is preserved.
                    # Reclaim is NOT a new mitigation event.

                    break

            # -------------------------------------------------
            # Bearish VI
            # -------------------------------------------------

            else:

                if (
                    candle.close >= vi.upper
                    and vi.status != HTFViStatus.RECLAIMED
                ):

                    vi.status = HTFViStatus.RECLAIMED
                    # if not vi.is_mitigated:
                    #     vi.mitigation_time = candle.timestamp
                    vi.mitigation_time = candle.timestamp
                    vi.is_mitigated = True
                    vi.is_touched = False

                    # mitigation_time is preserved.

                    break