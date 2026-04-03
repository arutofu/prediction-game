DISCIPLINES: dict[str, dict] = {
    "dota2": {
        "title": "Dota 2",
        "markers": [
            "hero portraits bar at top",
            "kill feed in top-left",
            "radiant and dire score with game timer",
            "minimap in bottom-left",
        ],
        "url_keywords": ["dota", "dreamleague", "esl", "ti", "pgl"],
        "prediction_templates": [
            {"title": "Когда произойдет следующее убийство?", "event_type": "kill"},
        ],
    },
    "football": {
        "title": "Футбол",
        "markers": [
            "scoreboard overlay with teams and score",
            "match clock",
            "field broadcast view",
            "event popup cards and substitutions",
        ],
        "url_keywords": ["football", "soccer", "fifa", "uefa", "laliga", "premierleague"],
        "prediction_templates": [
            {"title": "Когда будет следующий гол?", "event_type": "goal"},
            {"title": "Будет ли жёлтая карточка в ближайшие 5 минут?", "event_type": "yellow_card"},
            {"title": "Будет ли красная карточка до конца тайма?", "event_type": "red_card"},
        ],
    },
}

