from pydantic import BaseModel, Field

from app.agents.llm import fast_llm
from app.database.schema_cache import get_schema_text


class ExtractedEntity(BaseModel):
    value: str = Field(description="Exact entity mentioned by the user")
    entity_type: str = Field(
        description="Type of entity, such as customer, product, city, or date"
    )
    attribute: str = Field(
        description="Database column for the entity, as table.column (e.g. customers.name)"
    )


class EntityExtraction(BaseModel):
    entities: list[ExtractedEntity] = Field(default_factory=list)


# Built once and reused: the fast model, forced to return an EntityExtraction
structured_llm = fast_llm.with_structured_output(EntityExtraction)


def extract_entities(question: str, schema: str | None = None) -> EntityExtraction:
    """Extract entities from the question.

    schema: schema text; read from the database when omitted.
    """
    if schema is None:
        schema = get_schema_text()

    prompt = f"""
    You are an entity extraction assistant for a Text-to-SQL application.

    Extract important entities from the user's question.

    Database schema:
    {schema}

    Possible entities include:
    - Customer names
    - Product names
    - Cities
    - Dates

    Rules:
    1. Extract only entities explicitly mentioned.
    2. Do not invent entity values.
    3. Identify the appropriate entity type.
    4. The attribute MUST be a real column from the schema above,
       written as table.column (for example: customers.name).
       Never invent a column name.
    5. Users often write names casually: lowercase, plural, or abbreviated.
       Still extract them, using the word exactly as the user wrote it.
       For example, in "how many laptops did priya order?" extract
       "laptops" (product, products.product_name) and
       "priya" (customer, customers.name).
       Do not extract generic words that are not a specific item,
       such as "customers", "products" or "orders".
    6. If no entities are found, return an empty list.

    User question: {question}
    """

    result = structured_llm.invoke(prompt)

    return result
