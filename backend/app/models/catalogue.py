from pydantic import BaseModel, ConfigDict, Field

from app.models.candidates import ParkingStatus


class CatalogueStationParking(BaseModel):
    model_config = ConfigDict(extra="ignore")

    status: ParkingStatus = "unknown"


class CatalogueStation(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    name: str
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    services: list[str] = Field(default_factory=list)
    parking: CatalogueStationParking | None = None


class TransitCatalogue(BaseModel):
    model_config = ConfigDict(extra="ignore")

    schemaVersion: str
    transitStations: list[CatalogueStation]
