from typing import Literal

from pydantic import AliasChoices, BaseModel, Field, computed_field, model_validator


class LearningGradingQuestion(BaseModel):
    index: int = Field(ge=0, le=199)
    title: str = Field(min_length=1, max_length=2000)
    type: Literal["填空", "问答"]
    score: float = Field(
        ge=0, le=100_000, validation_alias=AliasChoices("score", "max_score")
    )
    expected: list[str] = Field(min_length=1, max_length=20)
    answers: list[str] = Field(min_length=1, max_length=20)


class LearningGradingRequest(BaseModel):
    questions: list[LearningGradingQuestion] = Field(min_length=1, max_length=12)

    @model_validator(mode="after")
    def unique_indexes(self):
        if len({question.index for question in self.questions}) != len(self.questions):
            raise ValueError("题号不能重复")
        return self


class LearningGradingDecision(BaseModel):
    index: int = Field(ge=0, le=199, strict=True)
    score: float = Field(ge=0)
    reason: str = Field(min_length=1, max_length=300)

    @computed_field
    @property
    def mark(self) -> float:
        """CRM 试卷制作页使用 mark 读取建议分。"""
        return self.score


class LearningGradingModelResult(BaseModel):
    results: list[LearningGradingDecision]


class LearningGradingResult(BaseModel):
    results: list[LearningGradingDecision]
    total_score: float
