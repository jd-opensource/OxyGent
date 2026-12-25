"""Built-in sample resource set for the 'Getting Started' onboarding flow.

Each entry is a typical Agent Tool — name, content (the tool definition / capability
summary), notes (extra context), descriptors (production-active phrases users might
use to invoke the tool), and test_queries (held-out evaluation queries).

Importing this set lets a brand-new user see a working recall in ~30 seconds.
"""

SAMPLE_RESOURCES = [
    {
        "name": "search_flights",
        "content": "Search and book flights between airports. Args: origin (IATA code), destination (IATA code), departure_date (YYYY-MM-DD), return_date (optional, YYYY-MM-DD), passengers (int).",
        "notes": "Travel planning tool. Returns flight options sorted by price.",
        "tags": ["travel", "booking"],
        "descriptors": [
            "book a flight",
            "search for flights",
            "find airline tickets",
            "buy plane tickets",
            "look up flight options",
        ],
        "candidates": [],
        "test_queries": [
            "I need to fly from SFO to JFK next Friday",
            "What flights are there to Tokyo?",
        ],
    },
    {
        "name": "get_weather",
        "content": "Return current weather and 7-day forecast for a location. Args: location (city name or coordinates), units (metric|imperial, default metric).",
        "notes": "Weather lookup. Backed by OpenWeather API.",
        "tags": ["weather", "info"],
        "descriptors": [
            "check the weather",
            "get weather forecast",
            "is it going to rain",
            "current temperature",
            "weather conditions",
        ],
        "candidates": [],
        "test_queries": [
            "Will it rain in Seattle tomorrow?",
            "How hot is it in Phoenix today?",
        ],
    },
    {
        "name": "send_email",
        "content": "Compose and send an email. Args: to (list of addresses), subject, body, cc (optional), attachments (optional).",
        "notes": "Outbound email tool. Requires confirmation before sending.",
        "tags": ["communication", "email"],
        "descriptors": [
            "send an email",
            "compose email",
            "email someone",
            "draft and send a message",
            "write an email",
        ],
        "candidates": [],
        "test_queries": [
            "Email Bob the meeting notes",
            "Send a reminder to the team about Friday's deadline",
        ],
    },
    {
        "name": "query_database",
        "content": "Run a read-only SQL query against the analytics database. Args: query (SQL string), max_rows (int, default 1000).",
        "notes": "Read-only access. Schema is documented at /docs/schema.",
        "tags": ["data", "sql"],
        "descriptors": [
            "run a SQL query",
            "query the database",
            "fetch rows from a table",
            "look up data in the warehouse",
            "execute analytics query",
        ],
        "candidates": [],
        "test_queries": [
            "How many users signed up last month?",
            "Show me the top 10 products by revenue",
        ],
    },
    {
        "name": "create_calendar_event",
        "content": "Create an event on the user's calendar. Args: title, start (ISO datetime), end (ISO datetime), attendees (list of emails), location (optional).",
        "notes": "Defaults to the user's primary calendar.",
        "tags": ["calendar", "scheduling"],
        "descriptors": [
            "schedule a meeting",
            "create calendar event",
            "block time on calendar",
            "set up an appointment",
            "add to my calendar",
        ],
        "candidates": [],
        "test_queries": [
            "Book a 30-minute call with Alice next Tuesday at 3pm",
            "Schedule lunch with the design team Thursday",
        ],
    },
    {
        "name": "translate_text",
        "content": "Translate text between languages. Args: text, source_lang (auto by default), target_lang (BCP-47 code).",
        "notes": "Auto-detects source language when not specified.",
        "tags": ["language", "i18n"],
        "descriptors": [
            "translate text",
            "convert language",
            "translate to English",
            "say this in another language",
            "language translation",
        ],
        "candidates": [],
        "test_queries": [
            "How do you say 'thank you' in Japanese?",
            "Translate this paragraph to Spanish",
        ],
    },
    {
        "name": "summarize_document",
        "content": "Produce a concise summary of a document. Args: document (text or URL), max_length (int, default 200 words), style (bullet|paragraph).",
        "notes": "Long inputs are chunked automatically.",
        "tags": ["text", "ai"],
        "descriptors": [
            "summarize this document",
            "give me the key points",
            "tldr",
            "shorten this article",
            "extract main ideas",
        ],
        "candidates": [],
        "test_queries": [
            "Summarize this PDF for me",
            "What are the main takeaways from this article?",
        ],
    },
    {
        "name": "search_web",
        "content": "Search the public web and return top-N results. Args: query, num_results (int, default 10), recency (any|day|week|month).",
        "notes": "Backed by a general web search API.",
        "tags": ["search", "web"],
        "descriptors": [
            "search the web",
            "google something",
            "find information online",
            "look up on the internet",
            "web search",
        ],
        "candidates": [],
        "test_queries": [
            "Find recent news about electric vehicles",
            "Look up the population of Iceland",
        ],
    },
]
