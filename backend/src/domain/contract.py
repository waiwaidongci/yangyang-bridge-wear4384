"""Input contract for 钢桥伸缩缝磨耗估计."""
from pydantic import BaseModel, ConfigDict, Field


SLUG = 'yangyang-bridge-wear'
TITLE = '钢桥伸缩缝磨耗估计'
METHOD = '随机森林回归'
TEAM = '岭川市政桥务巡检组'
WORKFLOW = '根据过车计数、伸缩量、积水小时和上次换缝日龄估计巡检间隔内的磨耗量。'
DOWNSTREAM = '交接样点预测、树林离散度和需人工量尺的优先列表。'
RESOURCE = 'joint-surveys'
SAMPLE_FILE = 'bridge-joint-w18.csv'
MIN_ROWS = 35


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True)
    id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    axles: float = Field(ge=100, le=50000)
    travel_mm: float = Field(ge=0, le=60)
    wet_hours: float = Field(ge=0, le=300)
    age_days: float = Field(ge=1, le=2500)
    wear_mm: float = Field(ge=0, le=35)


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    trees: int = Field(40, ge=12, le=100)


def normalize(rows):
    identifiers = {row["id"] for row in rows}
    if len(identifiers) != len(rows):
        raise ValueError("Observation IDs must be unique within a batch.")
    return rows
