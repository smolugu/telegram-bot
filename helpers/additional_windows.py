ADDITIONAL_WINDOWS = [

    # London / Early NY manipulation window
    {
        "name": "london_reversal",
        "start": {"hour": 3, "minute": 0},
        "end": {"hour": 5, "minute": 0}
    },

    # NY Lunch reversal window
    # {
    #     "name": "ny_lunch",
    #     "start": {"hour": 12, "minute": 0},
    #     "end": {"hour": 13, "minute": 30}
    # },

    # NY Lunch reversal window
    {
        "name": "ny_am",
        "start": {"hour": 10, "minute": 0},
        "end": {"hour": 13, "minute": 45}
    }
]

SPECIFIC_WINDOWS = {
    
    # "ny_am_lunch": ("10:00", "13:00"),
    # "london_reversal": ("03:00", "06:30"),
    "7h_wick_0100": ("00:00", "02:30"),
    "post_1AM_IB": ("02:00", "07:30"),
    "7h_wick_0800": ("07:00", "10:00"),
    "post_8AM_IB": ("09:30", "14:30"),
    "7h_wick_1500": ("14:00", "17:00")
}


