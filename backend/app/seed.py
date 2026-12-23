"""Validate official data without altering the source JSON or IDs."""
import json
from pathlib import Path
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

DATA_DIR = Path(__file__).resolve().parents[2] / 'data'
SPICE_WORDS = {0: 'none', 1: 'mild', 2: 'mild', 3: 'medium', 4: 'hot', 5: 'hot'}
ALLERGENS = {'dairy', 'gluten', 'soy', 'peanut', 'tree_nut', 'egg', 'shellfish'}


class Restaurant(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')
    id: str = Field(pattern=r'^R\d{3}$')
    name: str = Field(min_length=1)
    city: str = Field(min_length=1)
    cuisine: str = Field(min_length=1)
    description: str
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    rating: float = Field(ge=0, le=5)
    open_hours: str
    is_open: bool
    price_band: int = Field(ge=1, le=4)


class Dish(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')
    id: str = Field(pattern=r'^D\d{4}$')
    restaurant_id: str
    name: str = Field(min_length=1)
    veg_type: Literal['veg', 'egg', 'nonveg']
    jain_friendly: bool
    spice_level: int = Field(ge=0, le=5)
    allergens: list[str]
    price: int = Field(gt=0)
    prep_minutes: int = Field(gt=0)
    rating: float = Field(ge=0, le=5)

    @model_validator(mode='after')
    def check_metadata(self):
        if not set(self.allergens) <= ALLERGENS:
            raise ValueError('unknown allergen in catalog')
        if self.jain_friendly and self.veg_type != 'veg':
            raise ValueError('Jain dish must be vegetarian')
        return self


def build_seed(data_dir=DATA_DIR):
    restaurants = [Restaurant.model_validate(r).model_dump() for r in json.loads((data_dir / 'restaurants.json').read_text())]
    dishes = [Dish.model_validate(d).model_dump() for d in json.loads((data_dir / 'dishes.json').read_text())]
    r_by_id = {r['id']: r for r in restaurants}
    if len(r_by_id) != len(restaurants) or len({d['id'] for d in dishes}) != len(dishes):
        raise ValueError('duplicate catalog IDs')
    prep = {r['id']: [] for r in restaurants}
    for d in dishes:
        if d['restaurant_id'] not in r_by_id:
            raise ValueError(f"orphan dish {d['id']}")
        r = r_by_id[d['restaurant_id']]
        prep[r['id']].append(d['prep_minutes'])
        d['spice_level_num'] = d['spice_level']
        d['spice_level'] = SPICE_WORDS[d['spice_level']]
        d['description'] = ''
        d['is_veg'] = d['veg_type'] == 'veg'
        d['contains_egg'] = d['veg_type'] == 'egg'
        # Only trusted structured fields; omit adversarial free-text descriptions.
        d['search_text'] = f"{d['name']}. {r['cuisine']}. {d['veg_type']}. Spice: {d['spice_level']}."
        if d['jain_friendly']:
            d['search_text'] += ' Jain-friendly.'
    for r in restaurants:
        values = prep[r['id']]
        if not values:
            raise ValueError(f"restaurant {r['id']} has no menu")
        r['prep_time_min'] = round(sum(values) / len(values))
        r['distance_km'] = 2.5  # shortcut: simulated distance until address coordinates exist
    return restaurants, dishes
