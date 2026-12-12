import time

from app.agents.entity_extractor import extract_entities
from app.database.schema import get_schema_text
from app.tools.entity_lookup import lookup_entities


questions = [
    "Where does Rahul live?",
    "How many laptops did priya order?",
    "Which customers live in hyderabad?",
    "did arjn buy any monitors",        # typo in the name
    "show orders for mo",               # matches Mobile and Monitor
    "What did Vikram buy?",             # not in the database
]

schema = get_schema_text()

for question in questions:

    print("\nQuestion:", question)

    start = time.perf_counter()
    extraction = extract_entities(question, schema=schema)
    extracted_at = time.perf_counter()
    lookups = lookup_entities(extraction.entities)
    done = time.perf_counter()

    print(f"  (extract {extracted_at - start:.2f}s, lookup {done - extracted_at:.2f}s)")

    if not lookups:
        print("  no entities")

    for r in lookups:
        print(f"  [{r.status:<10}] {r.message}")
