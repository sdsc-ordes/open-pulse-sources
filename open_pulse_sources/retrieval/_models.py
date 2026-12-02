from pydantic import BaseModel, ConfigDict


class InternalModel(BaseModel):
    model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)
