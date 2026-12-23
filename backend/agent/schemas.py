from pydantic import BaseModel, Field, StrictBool


class QueryAnalysis(BaseModel):
    """Result of the query understanding step."""

    standalone_query: str = Field(
        description="Self-contained, retrieval-friendly version of the question."
    )
    was_rewritten: bool = Field(
        description="True only if the question had to be changed."
    )


class ChunkGrade(BaseModel):
    index: int = Field(description="Index of the chunk as shown in the prompt.")
    relevant: StrictBool  # real true/false only; "yes", 1 etc. are rejected


class GradingResult(BaseModel):
    """One grade per retrieved chunk."""

    grades: list[ChunkGrade]


class RewrittenQuery(BaseModel):
    query: str = Field(description="Improved search query.")


class AnswerVerification(BaseModel):
    """Whether a generated answer is supported by the supplied chunks."""

    # StrictBool: only a real JSON true/false. "yes", "on", 1 etc. are rejected,
    # so a malformed verdict can never reach the routing decision.
    grounded: StrictBool = Field(
        description="True only if every material claim is supported by the chunks."
    )
    reason: str = Field(description="One or two sentences explaining the decision.")
    unsupported_claims: list[str] = Field(
        default_factory=list,
        description="Material claims in the answer that the chunks do not support."
    )
