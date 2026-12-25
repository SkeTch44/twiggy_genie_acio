"""Shared profile validation for signup, evaluator tokens and commerce."""
from typing import Literal
from pydantic import BaseModel, Field, field_validator, model_validator

CITIES = ('Bengaluru', 'Mumbai', 'Delhi', 'Hyderabad', 'Chennai', 'Pune')
ALIASES = {'milk': 'dairy', 'peanuts': 'peanut', 'groundnut': 'peanut',
           'groundnuts': 'peanut', 'tree_nuts': 'tree_nut', 'eggs': 'egg',
           'soybean': 'soy', 'soybeans': 'soy', 'wheat': 'gluten'}
ALLERGENS = {'dairy', 'gluten', 'soy', 'peanut', 'tree_nut', 'egg', 'shellfish'}


def normalize_allergen(value):
    key = value.strip().lower().replace('-', '_').replace(' ', '_')
    return ALIASES.get(key, key)


class Profile(BaseModel):
    name: str = Field(default='', max_length=80)
    # No forced taste profile: a fresh account is unrestricted
    # ('nonveg' diet = everything allowed, no allergens, no budget cap).
    # Taste is optional and can be stated per order in chat instead.
    diet: Literal['veg', 'jain', 'eggetarian', 'nonveg'] = 'nonveg'
    allergens: list[str] = Field(default_factory=list, max_length=30)
    city: str = 'Delhi'
    budget: int = Field(default=1_000_000, ge=0, le=1_000_000, strict=True)
    address: str = Field(default='', max_length=500)
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)

    @field_validator('city')
    @classmethod
    def city_name(cls, value):
        value = {'bangalore': 'Bengaluru', 'new delhi': 'Delhi'}.get(value.strip().lower(), value.strip())
        for city in CITIES:
            if city.lower() == value.lower():
                return city
        raise ValueError('city is not supported')

    @field_validator('allergens')
    @classmethod
    def allergen_names(cls, values):
        normalized = {normalize_allergen(a) for a in values}
        if '' in normalized:
            raise ValueError('empty allergen')
        # Preserve unknown allergens: commerce fails closed rather than claiming safety.
        return sorted(normalized)

    @model_validator(mode='after')
    def coordinates_pair(self):
        if (self.lat is None) != (self.lng is None):
            raise ValueError('provide both lat and lng or neither')
        return self
