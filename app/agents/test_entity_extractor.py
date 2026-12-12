import time

from app.agents.entity_extractor import extract_entities
from app.database.schema import get_schema_text


questions = [
    "Where does Rahul live?",
    "Show me all products costing more than 5000",
    "Which customers live in Hyderabad?",
    "How many laptops did Priya order?",
    "list all customers and products",       # generic words: expect nothing
    "did arjun buy any phones",              # lowercase + plural
]

# Read the schema once instead of once per question
schema = get_schema_text()

for question in questions:

    print("\nQuestion:", question)

    start = time.perf_counter()
    result = extract_entities(question, schema=schema)
    elapsed = time.perf_counter() - start

    print(f"Extracted entities ({elapsed:.2f}s):")

    for entity in result.entities:
        print(entity.model_dump())
