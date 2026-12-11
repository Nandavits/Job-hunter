"""Companies to watch directly: Berlin/Germany start-ups and tech employers, data-tool companies, and Indian
start-ups and analytics firms. Job Hunter looks up each one's careers page by name (Greenhouse, Ashby, Lever,
Personio, Recruitee, Teamtailor, Workable, SmartRecruiters), keeps a page only when it belongs to the company
(or, for boards that don't name it, has jobs in Germany/India), and from then on reads it every round.
A few names are looked up per round (discovery.probe), so the whole list is covered within a day.
Big employers on Workday/SuccessFactors are in bigcompanies.py.
"""
from __future__ import annotations

import re

BERLIN = """
Delivery Hero, Zalando, HelloFresh, N26, Trade Republic, Revolut, Wise, Klarna, SumUp, Solaris, Raisin,
Scalable Capital, Bitpanda, Vivid Money, Qonto, Moss, Mambu, Candis, Billie, Mondu, Upvest, lemon.markets,
Almedia, Vinted, Distribusion, Flix, Babbel, Busuu, Lingoda, Blinkist, CoachHub, Ada Health, Doctolib, Kry,
Clue, Natural Cycles, FORMEL SKIN, Cosuno, Rabot Energy, Ostrom, Enpal, 1KOMMA5, Tibber, LichtBlick, gridX,
aedifion, Thermondo, mobile.de, AutoScout24, AUTO1 Group, heycar, FINN, MILES Mobility, Tier Mobility, Dott,
Lime, Bolt, Free Now, Wolt, Getir, Flink, Knuspr, Picnic, REWE digital, Kaufland e-commerce, Otto, About You,
Wayfair, Home24, Westwing, Mister Spex, Douglas, Flaconi, Emma Sleep, Personio, Celonis, GetYourGuide, Omio,
Trainline, HomeToGo, Holidu, Wunderflats, HousingAnywhere, ImmoScout24, McMakler, Homeday, Scout24,
Kleinanzeigen, SoundCloud, Spotify, Contentful, Commercetools, Pitch, Raycast, Hopper, Taxfix, Clark, Getsafe,
Wefox, Grover, Tourlane, Ecosia, Planetly, Plan A, Sennder, Forto, Zenjob, Heyjobs, Join, Kenjo, Factorial,
Spryker, Adjust, Mobimeo, Comtravo, Perdoo, Contentsquare, Quantum Systems, Helsing, Isar Aerospace,
Aleph Alpha, DeepL, Black Forest Labs, Parloa, Langdock, n8n, Buena, Tacto, Choco, Ory, Tanso, Speechmatics,
ElevenLabs, Synthesia, Riverty, Arvato, Axel Springer, Springer Nature, The Pioneer, Tagesspiegel, OneFootball,
Sportradar, DAZN, Seedtag, Criteo, Taboola, Adyen, Stripe, Checkout.com, Airwallex, Coinbase, Kraken,
Chainalysis, Ledger, Sorare, Parity Technologies, Gnosis, Safe, Web3 Foundation, Consensys, Protocol Labs,
Thoughtworks, Zühlke, adesso, Senacor, Sopra Steria, msg systems, mgm technology partners, iteratec,
codecentric, inovex, Reply, Publicis Sapient, Equal Experts, Trivago, BlaBlaCar, Airbnb, Booking.com,
Expedia Group, eBay, Etsy, Shopify, Automattic, Wix, Canva, Figma, Miro, Notion, Zendesk, HubSpot, Intercom,
Braze, Amplitude, Mixpanel, Twilio, Snowflake, Databricks, dbt Labs, Fivetran, Airbyte, Confluent, Elastic,
MongoDB, Redis, Neo4j, ClickHouse, MotherDuck, Exasol, Alteryx, ThoughtSpot, Sigma Computing, GoodData,
Metabase, Preset, Lightdash, Hex, Deepnote, Hugging Face, Mistral AI, Cohere, Grammarly, LanguageTool,
AssemblyAI, Runway, Stability AI, Dagster Labs, Prefect, Astronomer, Monte Carlo, Atlan, Collibra, Hightouch,
Census, Segment, RudderStack, PostHog, Supabase, Neon, Timescale, Starburst, Dremio, Tinybird, Cube Dev,
Sifflet, Soda, Count, Omni Analytics, Steep, Y42, Rasa, Merantix, Applied AI, Unzer, Penta, finleap,
Solarisbank, Pliant, Payhawk, Yokoy, Spendesk, Agicap, Pennylane, Circula, Navan, Personio, Workpath, Leapsome,
Sastrify, Tradelite, Lano, Remote, Deel, Oyster, Rippling, Lemon.io, Bettermile, Instafreight, Cargoboard,
Bunch, Juniqe, Vay, Kinaxia, Akelius, Vonovia, Covivio, Aroundtown, Engel & Völkers, Project A, Cherry Ventures,
Point Nine, Earlybird, HV Capital, Atlantic Labs, Speedinvest, Antler, Rocket Internet
"""

INDIA = """
PhonePe, Razorpay, Zerodha, Groww, CRED, Swiggy, Zomato, Blinkit, Zepto, Flipkart, Meesho, Myntra, Nykaa,
Mamaearth, boAt, Porter, Urban Company, Ola, Rapido, Dream11, Games24x7, Freshworks, Zoho, Chargebee,
BrowserStack, Postman, LambdaTest, Hasura, Sigmoid, Tiger Analytics, Fractal Analytics, LatentView Analytics,
Gramener, Quantiphi, Mu Sigma, ZS Associates, Tredence, MathCo, Course5 Intelligence, Polestar Solutions,
Atlan, ThoughtSpot, InMobi, Paytm, ShareChat, Unacademy, upGrad, PhysicsWallah, Lenskart, Licious,
Delhivery, Slice, Jupiter, Fi Money, Juspay, Cashfree Payments, Setu, Perfios, Innovaccer, Darwinbox,
Leena AI, Observe.AI, Uniphore, Yellow.ai, Haptik, Exotel, Whatfix, MoEngage, CleverTap, WebEngage, Mindtickle,
Druva, Icertis, Highradius, Amagi, Rebel Foods, Ninjacart, Dunzo, Udaan, OfBusiness, Spinny, Cars24, CarDekho,
PolicyBazaar, Acko, Digit Insurance, Navi, Ather Energy, Ola Electric
"""

INDIA_OR_GERMANY = re.compile(
    r"germany|deutschland|\bde\b|berlin|m[uü]nchen|munich|hamburg|frankfurt|k[oö]ln|cologne|stuttgart|"
    r"d[uü]sseldorf|leipzig|potsdam|remote|india|bangalore|bengaluru|hyderabad|chennai|delhi|gurgaon|gurugram|"
    r"noida|pune|mumbai|andhra|visakhapatnam|vijayawada", re.I)

PER_RUN = 40             # names looked up per round (on top of the names found in job ads)


def names() -> list[str]:
    out = []
    for block in (BERLIN, INDIA):
        out += [n.strip() for n in block.replace("\n", " ").split(",") if n.strip()]
    return list(dict.fromkeys(out))
