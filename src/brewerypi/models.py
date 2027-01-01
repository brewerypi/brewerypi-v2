"""BreweryPi domain models.

Hierarchy (containment chain):  Enterprise 1——* Site 1——* Area.
Lookup hierarchy:               Enterprise 1——* Lookup 1——* LookupValue.
Measurement units:              Enterprise 1——* MeasurementUnit.
Tag hierarchy:                  Area 1——* Tag 1——* TagValue.
  A Tag optionally references a Lookup (lookup-typed tag) or a
  MeasurementUnit (numeric tag).  For lookup-typed tags, TagValue stores the
  selected LookupValue via lookup_value_id (FK with RESTRICT — deleting a
  LookupValue that has recorded history is blocked).  For numeric tags,
  TagValue stores the measured float in the value column.

ElementTemplate is a site-scoped, self-referential template tree
(a top-level template has no parent). Element instances a template
(FV01, FV02 of a Fermenter template); its own parent tree mirrors the
template tree, and tag_area_id points at where its tags are stored.
ElementAttributeTemplate defines an attribute on an element template
(name + optional lookup or measurement unit, like Tag). ElementAttribute
realizes one on an element and wires it to the Tag holding its readings.

EventFrameTemplate is a batch type on an element template, self-referential
like its element template (a Brew nests a Mashing). EventFrame is one batch
window on an element; its source/destination self-FKs make it a transfer
between batches. EventFrameAttributeTemplate defines a batch attribute: a
measurement, which EventFrameAttribute wires, per element, to the Tag holding
its readings; or a property (is_property), whose one value per batch is an
EventFrameProperty -- what the batch is, such as its brand. Either kind may be
calculated (is_calculated): its formula's names are bound to other attribute
templates of the same batch type by CalculationInput rows. MeasurementView is
a named choice of a batch type's measurements, listed by MeasurementViewItem.

Access:  User 1——* Membership *——1 Enterprise  (role operator | admin).
  A Membership covers every site of its enterprise unless has_all_sites is
  False, in which case only the sites in MembershipSite.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from brewerypi.database import Base


class Enterprise(Base):
    __tablename__ = "enterprises"

    id: Mapped[int] = mapped_column(primary_key=True)
    abbreviation: Mapped[str] = mapped_column(String(10), unique=True)
    name: Mapped[str] = mapped_column(String(45), unique=True)
    description: Mapped[str | None] = mapped_column(String(255))

    sites: Mapped[list[Site]] = relationship(
        back_populates="enterprise",
        cascade="all, delete-orphan",
    )
    lookups: Mapped[list[Lookup]] = relationship(
        back_populates="enterprise",
        cascade="all, delete-orphan",
    )
    measurement_units: Mapped[list[MeasurementUnit]] = relationship(
        back_populates="enterprise",
        cascade="all, delete-orphan",
    )
    memberships: Mapped[list[Membership]] = relationship(
        back_populates="enterprise",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return f"<Enterprise {self.name!r}>"


class Site(Base):
    __tablename__ = "sites"
    __table_args__ = (
        UniqueConstraint("abbreviation", "enterprise_id"),
        UniqueConstraint("enterprise_id", "name"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    enterprise_id: Mapped[int] = mapped_column(
        ForeignKey("enterprises.id"), index=True
    )
    abbreviation: Mapped[str] = mapped_column(String(10))
    name: Mapped[str] = mapped_column(String(45))
    description: Mapped[str | None] = mapped_column(String(255))
    # IANA zone (e.g. "America/New_York"); readings are stored UTC and
    # converted at the tool boundary. Backfilled to "UTC" for existing rows.
    timezone: Mapped[str] = mapped_column(
        String(64), default="UTC", server_default="UTC"
    )

    enterprise: Mapped[Enterprise] = relationship(back_populates="sites")
    areas: Mapped[list[Area]] = relationship(
        back_populates="site",
        cascade="all, delete-orphan",
    )
    element_templates: Mapped[list[ElementTemplate]] = relationship(
        back_populates="site",
        cascade="all, delete-orphan",
    )
    membership_sites: Mapped[list[MembershipSite]] = relationship(
        back_populates="site",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return f"<Site {self.name!r}>"


class Area(Base):
    __tablename__ = "areas"
    __table_args__ = (
        UniqueConstraint("abbreviation", "site_id"),
        UniqueConstraint("name", "site_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id"), index=True)
    abbreviation: Mapped[str] = mapped_column(String(10))
    name: Mapped[str] = mapped_column(String(45))
    description: Mapped[str | None] = mapped_column(String(255))

    site: Mapped[Site] = relationship(back_populates="areas")
    tags: Mapped[list[Tag]] = relationship(
        back_populates="area",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return f"<Area {self.name!r}>"


class Lookup(Base):
    __tablename__ = "lookups"
    __table_args__ = (
        UniqueConstraint("enterprise_id", "name"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    enterprise_id: Mapped[int] = mapped_column(
        ForeignKey("enterprises.id"), index=True
    )
    name: Mapped[str] = mapped_column(String(45))

    enterprise: Mapped[Enterprise] = relationship(back_populates="lookups")
    lookup_values: Mapped[list[LookupValue]] = relationship(
        back_populates="lookup",
        cascade="all, delete-orphan",
    )
    tags: Mapped[list[Tag]] = relationship(back_populates="lookup")

    def __repr__(self) -> str:
        return f"<Lookup {self.name!r}>"


class LookupValue(Base):
    __tablename__ = "lookup_values"
    __table_args__ = (UniqueConstraint("name", "lookup_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    lookup_id: Mapped[int] = mapped_column(
        ForeignKey("lookups.id"), index=True
    )
    name: Mapped[str] = mapped_column(String(45))
    is_selectable: Mapped[bool] = mapped_column()

    lookup: Mapped[Lookup] = relationship(back_populates="lookup_values")
    # passive_deletes=True lets the DB enforce ON DELETE RESTRICT rather than
    # having SQLAlchemy null out lookup_value_id before the DELETE.
    tag_values: Mapped[list[TagValue]] = relationship(
        back_populates="lookup_value",
        passive_deletes=True,
    )

    def __repr__(self) -> str:
        return f"<LookupValue {self.name!r}>"


class MeasurementUnit(Base):
    __tablename__ = "measurement_units"
    __table_args__ = (
        UniqueConstraint("abbreviation", "enterprise_id"),
        UniqueConstraint("enterprise_id", "name"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    enterprise_id: Mapped[int] = mapped_column(
        ForeignKey("enterprises.id"), index=True
    )
    abbreviation: Mapped[str] = mapped_column(String(10))
    name: Mapped[str] = mapped_column(String(45))
    description: Mapped[str | None] = mapped_column(String(255))

    enterprise: Mapped[Enterprise] = relationship(
        back_populates="measurement_units"
    )
    tags: Mapped[list[Tag]] = relationship(back_populates="measurement_unit")

    def __repr__(self) -> str:
        return f"<MeasurementUnit {self.name!r}>"


class Tag(Base):
    __tablename__ = "tags"
    __table_args__ = (
        UniqueConstraint("area_id", "name"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    area_id: Mapped[int] = mapped_column(ForeignKey("areas.id"), index=True)
    lookup_id: Mapped[int | None] = mapped_column(
        ForeignKey("lookups.id"), index=True
    )
    measurement_unit_id: Mapped[int | None] = mapped_column(
        ForeignKey("measurement_units.id"), index=True
    )
    # 255 (not 45) to hold generated element attribute tag paths, e.g.
    # "Cellar.FV01.Temperature".
    name: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(String(255))

    area: Mapped[Area] = relationship(back_populates="tags")
    lookup: Mapped[Lookup | None] = relationship(back_populates="tags")
    measurement_unit: Mapped[MeasurementUnit | None] = relationship(
        back_populates="tags"
    )
    tag_values: Mapped[list[TagValue]] = relationship(
        back_populates="tag",
        cascade="all, delete-orphan",
    )
    # No cascade: the FK is RESTRICT, so a wired tag can't be deleted while
    # an element attribute points at it (the service layer unwires first).
    element_attributes: Mapped[list[ElementAttribute]] = relationship(
        back_populates="tag",
        passive_deletes="all",
    )
    # Same for event frame attributes.
    event_frame_attributes: Mapped[list[EventFrameAttribute]] = relationship(
        back_populates="tag",
        passive_deletes="all",
    )

    def __repr__(self) -> str:
        return f"<Tag {self.name!r}>"


class TagValue(Base):
    __tablename__ = "tag_values"
    __table_args__ = (
        CheckConstraint(
            "(value IS NOT NULL) + (lookup_value_id IS NOT NULL) = 1",
            name="value_xor_lookup_value_id",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    tag_id: Mapped[int] = mapped_column(ForeignKey("tags.id"), index=True)
    observed_at: Mapped[datetime] = mapped_column()
    value: Mapped[float | None] = mapped_column()
    lookup_value_id: Mapped[int | None] = mapped_column(
        ForeignKey("lookup_values.id", ondelete="RESTRICT"), index=True
    )
    # Who entered it, and who last corrected it. NULL means not known: a row
    # from before attribution, or a server run without sign-in. RESTRICT: a
    # departed brewer's readings still need an author, so deactivate them.
    recorded_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )
    updated_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )

    tag: Mapped[Tag] = relationship(back_populates="tag_values")
    lookup_value: Mapped[LookupValue | None] = relationship(
        back_populates="tag_values"
    )

    def __repr__(self) -> str:
        return (
            f"<TagValue tag_id={self.tag_id!r}"
            f" observed_at={self.observed_at!r}>"
        )


class ElementTemplate(Base):
    __tablename__ = "element_templates"
    __table_args__ = (UniqueConstraint("site_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(
        ForeignKey("sites.id"), index=True
    )
    # Self-referential parent: NULL for a top-level template.
    parent_id: Mapped[int | None] = mapped_column(
        ForeignKey("element_templates.id"), index=True
    )
    name: Mapped[str] = mapped_column(String(45))
    description: Mapped[str | None] = mapped_column(String(255))
    # Single-occupancy: when True, event frames on an element of this template
    # may not overlap in time (across any template). False = unlimited
    # concurrency (an umbrella like a brewhouse). Backfilled True.
    exclusive: Mapped[bool] = mapped_column(
        default=True, server_default=text("1")
    )

    site: Mapped[Site] = relationship(back_populates="element_templates")
    parent: Mapped[ElementTemplate | None] = relationship(
        back_populates="children",
        remote_side="ElementTemplate.id",
    )
    children: Mapped[list[ElementTemplate]] = relationship(
        back_populates="parent",
        cascade="all, delete-orphan",
    )
    elements: Mapped[list[Element]] = relationship(
        back_populates="element_template",
        cascade="all, delete-orphan",
    )
    attribute_templates: Mapped[list[ElementAttributeTemplate]] = (
        relationship(
            back_populates="element_template",
            cascade="all, delete-orphan",
        )
    )
    event_frame_templates: Mapped[list[EventFrameTemplate]] = relationship(
        back_populates="element_template",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return f"<ElementTemplate {self.name!r}>"


class Element(Base):
    __tablename__ = "elements"
    # Child names are unique within their parent element. Root elements
    # (parent_id NULL) are kept unique within their element_template by the
    # service layer, since a plain unique constraint can't span NULL parents.
    __table_args__ = (UniqueConstraint("parent_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    element_template_id: Mapped[int] = mapped_column(
        ForeignKey("element_templates.id"), index=True
    )
    # Where this element's tags will be stored; assignable later.
    tag_area_id: Mapped[int | None] = mapped_column(
        ForeignKey("areas.id"), index=True
    )
    # Self-referential parent: NULL for a top-level element.
    parent_id: Mapped[int | None] = mapped_column(
        ForeignKey("elements.id"), index=True
    )
    name: Mapped[str] = mapped_column(String(45))
    description: Mapped[str | None] = mapped_column(String(255))

    element_template: Mapped[ElementTemplate] = relationship(
        back_populates="elements"
    )
    tag_area: Mapped[Area | None] = relationship()
    parent: Mapped[Element | None] = relationship(
        back_populates="children",
        remote_side="Element.id",
    )
    children: Mapped[list[Element]] = relationship(
        back_populates="parent",
        cascade="all, delete-orphan",
    )
    attributes: Mapped[list[ElementAttribute]] = relationship(
        back_populates="element",
        cascade="all, delete-orphan",
    )
    event_frames: Mapped[list[EventFrame]] = relationship(
        back_populates="element",
        cascade="all, delete-orphan",
    )
    event_frame_attributes: Mapped[list[EventFrameAttribute]] = relationship(
        back_populates="element",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return f"<Element {self.name!r}>"


class ElementAttributeTemplate(Base):
    __tablename__ = "element_attribute_templates"
    __table_args__ = (UniqueConstraint("element_template_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    element_template_id: Mapped[int] = mapped_column(
        ForeignKey("element_templates.id"), index=True
    )
    # Type: lookup-typed (lookup_id) or numeric (measurement_unit_id) or
    # neither -- mutually exclusive, mirroring Tag. Both must belong to the
    # template's enterprise (enforced in the service layer).
    lookup_id: Mapped[int | None] = mapped_column(
        ForeignKey("lookups.id"), index=True
    )
    measurement_unit_id: Mapped[int | None] = mapped_column(
        ForeignKey("measurement_units.id"), index=True
    )
    name: Mapped[str] = mapped_column(String(45))
    description: Mapped[str | None] = mapped_column(String(255))

    element_template: Mapped[ElementTemplate] = relationship(
        back_populates="attribute_templates"
    )
    element_attributes: Mapped[list[ElementAttribute]] = relationship(
        back_populates="element_attribute_template",
        cascade="all, delete-orphan",
    )
    lookup: Mapped[Lookup | None] = relationship()
    measurement_unit: Mapped[MeasurementUnit | None] = relationship()

    def __repr__(self) -> str:
        return f"<ElementAttributeTemplate {self.name!r}>"


class ElementAttribute(Base):
    """An attribute template realized on one element, wired to a tag.

    ``owns_tag`` records how the tag got here: True when the app auto-created
    it for this attribute (so it is removed with the attribute, provided it
    has no readings), False when an existing tag was adopted by name (the tag
    predates this attribute and may be shared, so only the link is removed).
    """

    __tablename__ = "element_attributes"
    __table_args__ = (
        UniqueConstraint("element_id", "element_attribute_template_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    element_id: Mapped[int] = mapped_column(
        ForeignKey("elements.id"), index=True
    )
    element_attribute_template_id: Mapped[int] = mapped_column(
        ForeignKey("element_attribute_templates.id"), index=True
    )
    # RESTRICT: a tag can't be deleted out from under a wired attribute.
    tag_id: Mapped[int] = mapped_column(
        ForeignKey("tags.id", ondelete="RESTRICT"), index=True
    )
    owns_tag: Mapped[bool] = mapped_column(default=True)

    element: Mapped[Element] = relationship(back_populates="attributes")
    element_attribute_template: Mapped[ElementAttributeTemplate] = (
        relationship(back_populates="element_attributes")
    )
    tag: Mapped[Tag] = relationship(
        back_populates="element_attributes",
        passive_deletes="all",
    )

    def __repr__(self) -> str:
        return (
            f"<ElementAttribute element_id={self.element_id!r}"
            f" tag_id={self.tag_id!r}>"
        )


class EventFrameTemplate(Base):
    """A type of event frame (batch window) defined for an element template.

    Self-referential like ElementTemplate: a "Brew" template on a Brewhouse
    can have a "Mashing" child template on the Brewhouse's Mash Mixer child
    (the A1 mirror rule is enforced in the service layer). Name is unique per
    element template.

    ``step_order`` is the position of this step within its parent process --
    Mashing 1, Lautering 2, Boil 3 -- and is unique among siblings. A
    top-level template is not a step inside anything (it IS the process), so
    it always carries 1; that is why the unique constraint on
    ``(parent_id, step_order)`` is enough on its own. Every row where
    uniqueness matters has a non-NULL ``parent_id``, and SQL's NULL-is-never-
    equal-to-NULL rule only exempts the top-level rows, where two templates
    both holding 1 is the intended outcome rather than a collision.

    ``parent_flow`` marks a nested step that moves beer and says which end of
    that transfer its parent batch is: ``"source"`` when the step draws from
    the batch it sits inside (a Wort cooling inside a Brew), ``"destination"``
    when it delivers into it (a Yeast pitch inside a Wort cooling). The
    service fills that end in on every frame of the template, so only the
    other end is ever chosen. NULL for a step that moves nothing, and always
    NULL at top level, where there is no parent to imply.

    ``flows`` lists the batch types each other end may be; an end with none
    can't be linked at all (see EventFrameTemplateFlow).

    ``is_source_required`` stops a batch starting without its source, and
    ``is_destination_required`` stops one finishing without its destination.
    Neither applies to an end with no types listed, or one the parent fills
    in (service-enforced).
    """

    __tablename__ = "event_frame_templates"
    __table_args__ = (
        UniqueConstraint("element_template_id", "name"),
        UniqueConstraint("parent_id", "step_order"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    element_template_id: Mapped[int] = mapped_column(
        ForeignKey("element_templates.id"), index=True
    )
    parent_id: Mapped[int | None] = mapped_column(
        ForeignKey("event_frame_templates.id"), index=True
    )
    step_order: Mapped[int] = mapped_column(default=1)
    parent_flow: Mapped[str | None] = mapped_column(String(11))
    is_source_required: Mapped[bool] = mapped_column(
        default=False, server_default=text("0")
    )
    is_destination_required: Mapped[bool] = mapped_column(
        default=False, server_default=text("0")
    )
    name: Mapped[str] = mapped_column(String(45))
    description: Mapped[str | None] = mapped_column(String(255))

    element_template: Mapped[ElementTemplate] = relationship(
        back_populates="event_frame_templates"
    )
    parent: Mapped[EventFrameTemplate | None] = relationship(
        back_populates="children",
        remote_side="EventFrameTemplate.id",
    )
    children: Mapped[list[EventFrameTemplate]] = relationship(
        back_populates="parent",
        cascade="all, delete-orphan",
    )
    attribute_templates: Mapped[list[EventFrameAttributeTemplate]] = (
        relationship(
            back_populates="event_frame_template",
            cascade="all, delete-orphan",
        )
    )
    flows: Mapped[list[EventFrameTemplateFlow]] = relationship(
        foreign_keys="EventFrameTemplateFlow.event_frame_template_id",
        back_populates="event_frame_template",
        cascade="all, delete-orphan",
    )
    # Rules on other templates that name this one: they go when it does.
    allowed_by: Mapped[list[EventFrameTemplateFlow]] = relationship(
        foreign_keys="EventFrameTemplateFlow.allowed_template_id",
        back_populates="allowed_template",
        cascade="all",
    )
    measurement_views: Mapped[list[MeasurementView]] = relationship(
        back_populates="event_frame_template",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return f"<EventFrameTemplate {self.name!r}>"


class EventFrameTemplateFlow(Base):
    """One batch type allowed at one end of another's transfers.

    A Wort cooling with a ``source`` row naming Brew and a ``destination``
    row naming Fermentation may link to those and nothing else. An end with
    no rows can't be linked: a Brew holds no links itself, though a Wort
    cooling may still name it. Rows are about the batch that HOLDS the link,
    so the receiving type needs none. An end the parent batch fills in
    (``parent_flow``) never has rows. Both templates must be at the same
    site (service-enforced), and a rule goes when either one is deleted.
    """

    __tablename__ = "event_frame_template_flows"
    __table_args__ = (
        UniqueConstraint(
            "event_frame_template_id", "role", "allowed_template_id"
        ),
        CheckConstraint(
            "role IN ('source', 'destination')", name="role_known"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    event_frame_template_id: Mapped[int] = mapped_column(
        ForeignKey("event_frame_templates.id"), index=True
    )
    role: Mapped[str] = mapped_column(String(11))
    allowed_template_id: Mapped[int] = mapped_column(
        ForeignKey("event_frame_templates.id"), index=True
    )

    event_frame_template: Mapped[EventFrameTemplate] = relationship(
        foreign_keys=[event_frame_template_id], back_populates="flows"
    )
    allowed_template: Mapped[EventFrameTemplate] = relationship(
        foreign_keys=[allowed_template_id], back_populates="allowed_by"
    )

    def __repr__(self) -> str:
        return (
            f"<EventFrameTemplateFlow {self.role}"
            f" -> template_id={self.allowed_template_id!r}>"
        )


class EventFrameAttributeTemplate(Base):
    """An attribute defined on an event frame template.

    Same type pattern as an element attribute template (lookup-typed / numeric
    / neither, mutually exclusive, same-enterprise). Additionally carries a
    default start value and a default end value, which are written as readings
    on the wired tag at the frame's ``started_at`` and ``ended_at``. The
    defaults mirror TagValue's storage: a float (numeric) or a lookup value
    (lookup-typed); the lookup-value defaults must belong to ``lookup_id``.
    """

    __tablename__ = "event_frame_attribute_templates"
    __table_args__ = (
        UniqueConstraint("event_frame_template_id", "name"),
        CheckConstraint(
            "is_property OR NOT is_required",
            name="required_needs_property",
        ),
        CheckConstraint(
            "NOT is_property OR (default_end_value IS NULL"
            " AND default_end_lookup_value_id IS NULL)",
            name="property_no_end_default",
        ),
        CheckConstraint(
            "(is_calculated AND calculation IS NOT NULL)"
            " OR (NOT is_calculated AND calculation IS NULL)",
            name="calculation_matches_flag",
        ),
        CheckConstraint(
            "NOT is_calculated OR (NOT is_required AND lookup_id IS NULL"
            " AND default_start_value IS NULL AND default_end_value IS NULL"
            " AND default_start_lookup_value_id IS NULL"
            " AND default_end_lookup_value_id IS NULL)",
            name="calculated_is_numeric_without_entry",
        ),
        CheckConstraint(
            "decimal_places IS NULL OR (is_calculated"
            " AND decimal_places BETWEEN 0 AND 6)",
            name="decimal_places_for_calculated",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    event_frame_template_id: Mapped[int] = mapped_column(
        ForeignKey("event_frame_templates.id"), index=True
    )
    lookup_id: Mapped[int | None] = mapped_column(
        ForeignKey("lookups.id"), index=True
    )
    measurement_unit_id: Mapped[int | None] = mapped_column(
        ForeignKey("measurement_units.id"), index=True
    )
    name: Mapped[str] = mapped_column(String(45))
    description: Mapped[str | None] = mapped_column(String(255))
    # Defaults written as readings at started_at / ended_at. Numeric attrs use
    # the float columns; lookup-typed attrs use the lookup-value FKs.
    default_start_value: Mapped[float | None] = mapped_column()
    default_end_value: Mapped[float | None] = mapped_column()
    default_start_lookup_value_id: Mapped[int | None] = mapped_column(
        ForeignKey("lookup_values.id"), index=True
    )
    default_end_lookup_value_id: Mapped[int | None] = mapped_column(
        ForeignKey("lookup_values.id"), index=True
    )
    # A property is what a batch IS (its brand), not something measured during
    # it: one value per batch, kept in event_frame_properties rather than on a
    # tag, so batches running side by side can't share it. Fixed at creation.
    # Only a property can be required: a batch of this type can't start
    # without a value.
    is_property: Mapped[bool] = mapped_column(
        default=False, server_default=text("0")
    )
    is_required: Mapped[bool] = mapped_column(
        default=False, server_default=text("0")
    )
    # A calculated attribute is written only by the calculation engine, from
    # its formula; nobody enters or edits it. Fixed at creation. Numeric, not
    # required, and without defaults (the CHECKs above). The formula is kept
    # as written; its names are bound by calculation_inputs.
    is_calculated: Mapped[bool] = mapped_column(
        default=False, server_default=text("0")
    )
    calculation: Mapped[str | None] = mapped_column(String(500))
    # How many decimal places a calculated value is shown to; NULL shows it
    # as stored. Display only: the full value is kept, so changing it
    # rewrites nothing. Hand-entered values show as typed.
    decimal_places: Mapped[int | None] = mapped_column()

    event_frame_template: Mapped[EventFrameTemplate] = relationship(
        back_populates="attribute_templates"
    )
    calculation_inputs: Mapped[list[CalculationInput]] = relationship(
        foreign_keys="CalculationInput.event_frame_attribute_template_id",
        back_populates="calculated_template",
        cascade="all, delete-orphan",
        order_by="CalculationInput.variable",
    )
    event_frame_attributes: Mapped[list[EventFrameAttribute]] = relationship(
        back_populates="event_frame_attribute_template",
        cascade="all, delete-orphan",
    )
    properties: Mapped[list[EventFrameProperty]] = relationship(
        back_populates="event_frame_attribute_template",
        cascade="all, delete-orphan",
    )
    # A deleted measurement drops out of the views that show it.
    view_items: Mapped[list[MeasurementViewItem]] = relationship(
        back_populates="event_frame_attribute_template",
        cascade="all, delete-orphan",
    )
    lookup: Mapped[Lookup | None] = relationship()
    measurement_unit: Mapped[MeasurementUnit | None] = relationship()

    def __repr__(self) -> str:
        return f"<EventFrameAttributeTemplate {self.name!r}>"


class MeasurementView(Base):
    """A named choice of a batch type's measurements ("Daily checks").

    Narrows the list on a batch's page; shared by everyone at the site. At
    most one per batch type is the default, which the partial unique index
    enforces; with none, a batch opens on "All", which is never stored.
    """

    __tablename__ = "measurement_views"
    __table_args__ = (
        UniqueConstraint("event_frame_template_id", "name"),
        Index(
            "ix_measurement_views_one_default",
            "event_frame_template_id",
            unique=True,
            sqlite_where=text("is_default"),
            postgresql_where=text("is_default"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    event_frame_template_id: Mapped[int] = mapped_column(
        ForeignKey("event_frame_templates.id"), index=True
    )
    name: Mapped[str] = mapped_column(String(45))
    is_default: Mapped[bool] = mapped_column(
        default=False, server_default=text("0")
    )

    event_frame_template: Mapped[EventFrameTemplate] = relationship(
        back_populates="measurement_views"
    )
    items: Mapped[list[MeasurementViewItem]] = relationship(
        back_populates="measurement_view",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return f"<MeasurementView {self.name!r}>"


class MeasurementViewItem(Base):
    """One measurement a view shows.

    Always a measurement of the view's own batch type, never a property
    (service-enforced).
    """

    __tablename__ = "measurement_view_items"
    __table_args__ = (
        UniqueConstraint(
            "measurement_view_id", "event_frame_attribute_template_id"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    measurement_view_id: Mapped[int] = mapped_column(
        ForeignKey("measurement_views.id"), index=True
    )
    event_frame_attribute_template_id: Mapped[int] = mapped_column(
        ForeignKey("event_frame_attribute_templates.id"), index=True
    )

    measurement_view: Mapped[MeasurementView] = relationship(
        back_populates="items"
    )
    event_frame_attribute_template: Mapped[EventFrameAttributeTemplate] = (
        relationship(back_populates="view_items")
    )

    def __repr__(self) -> str:
        return (
            f"<MeasurementViewItem view_id={self.measurement_view_id!r}"
            f" -> template_id={self.event_frame_attribute_template_id!r}>"
        )


class EventFrame(Base):
    """An instance of an event frame template: one batch window on an element.

    Half-open interval [started_at, ended_at); a NULL ended_at means the frame
    is open (running). Times are stored UTC (naive) and converted at the tool
    boundary. Nests like the element/template trees (the A1 mirror and the
    overlap/containment guards live in the service layer). The name is a free
    label (not uniqueness-constrained).

    ``source_event_frame_id``/``destination_event_frame_id`` make a frame a
    *transfer*: beer moving out of one batch and into another, on whatever
    equipment performs the move. They are FLOW, not containment --
    ``parent_id`` is containment (a Mashing inside a Brew), obeying A1,
    while flow runs between siblings, may point at closed batches, and may
    legitimately cycle (a brite tank can send beer back to the fermentation it
    came from -- the same batch, so the same frame). Multiplicity lives in the
    number of transfer frames: two brews into one fermentation is two knockout
    frames sharing a destination. Both are nullable -- a packaging run has a
    source and no destination, and a destination is often set only once the
    receiving batch exists. RESTRICT: a batch cannot be deleted while a
    transfer still points at it.
    """

    __tablename__ = "event_frames"
    __table_args__ = (
        CheckConstraint(
            "ended_at IS NULL OR ended_at > started_at",
            name="ended_after_started",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    element_id: Mapped[int] = mapped_column(
        ForeignKey("elements.id"), index=True
    )
    event_frame_template_id: Mapped[int] = mapped_column(
        ForeignKey("event_frame_templates.id"), index=True
    )
    parent_id: Mapped[int | None] = mapped_column(
        ForeignKey("event_frames.id"), index=True
    )
    source_event_frame_id: Mapped[int | None] = mapped_column(
        ForeignKey("event_frames.id", ondelete="RESTRICT"), index=True
    )
    destination_event_frame_id: Mapped[int | None] = mapped_column(
        ForeignKey("event_frames.id", ondelete="RESTRICT"), index=True
    )
    name: Mapped[str] = mapped_column(String(45))
    started_at: Mapped[datetime] = mapped_column()
    ended_at: Mapped[datetime | None] = mapped_column()
    # Who started it, closed it, and last changed it afterwards; see the same
    # columns on TagValue. Reopening a frame clears ended_by_id.
    started_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )
    ended_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )
    updated_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )

    element: Mapped[Element] = relationship(back_populates="event_frames")
    event_frame_template: Mapped[EventFrameTemplate] = relationship()
    # Three self-referencing FKs, so every self-relationship below must say
    # which one it joins on -- SQLAlchemy cannot infer it.
    parent: Mapped[EventFrame | None] = relationship(
        back_populates="children",
        foreign_keys="EventFrame.parent_id",
        remote_side="EventFrame.id",
    )
    children: Mapped[list[EventFrame]] = relationship(
        back_populates="parent",
        foreign_keys="EventFrame.parent_id",
        cascade="all, delete-orphan",
    )
    # No reverse collections: flow links are queried, never cascaded through.
    source: Mapped[EventFrame | None] = relationship(
        foreign_keys="EventFrame.source_event_frame_id",
        remote_side="EventFrame.id",
    )
    destination: Mapped[EventFrame | None] = relationship(
        foreign_keys="EventFrame.destination_event_frame_id",
        remote_side="EventFrame.id",
    )
    properties: Mapped[list[EventFrameProperty]] = relationship(
        back_populates="event_frame",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return f"<EventFrame {self.name!r}>"


class CalculationInput(Base):
    """One name in a calculated attribute's formula, bound to its input.

    ADF's ``(OE - Gravity) / OE * 100`` has two: ``OE`` -> the OE property,
    ``Gravity`` -> the Gravity measurement. Bound by id rather than matched
    by name, so renaming an input leaves the formula working. The input is
    RESTRICT: it can't be deleted while a formula uses it. The calculated
    template takes its inputs with it.
    """

    __tablename__ = "calculation_inputs"
    __table_args__ = (
        UniqueConstraint("event_frame_attribute_template_id", "variable"),
        CheckConstraint(
            "input_template_id != event_frame_attribute_template_id",
            name="not_itself",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    event_frame_attribute_template_id: Mapped[int] = mapped_column(
        ForeignKey("event_frame_attribute_templates.id"), index=True
    )
    variable: Mapped[str] = mapped_column(String(45))
    input_template_id: Mapped[int] = mapped_column(
        ForeignKey("event_frame_attribute_templates.id", ondelete="RESTRICT"),
        index=True,
    )

    calculated_template: Mapped[EventFrameAttributeTemplate] = relationship(
        foreign_keys=[event_frame_attribute_template_id],
        back_populates="calculation_inputs",
    )
    input_template: Mapped[EventFrameAttributeTemplate] = relationship(
        foreign_keys=[input_template_id]
    )

    def __repr__(self) -> str:
        return (
            f"<CalculationInput {self.variable!r}"
            f" -> template_id={self.input_template_id!r}>"
        )


class EventFrameProperty(Base):
    """One property's value on one batch: what the batch is, such as its brand.

    FRAME-scoped, unlike EventFrameAttribute: two brews running side by side
    on one brewhouse share every tag, but never a property. The value is
    stored the way TagValue stores one (a number, or a lookup value, exactly
    one) with no time, because a property has none. Only the latest value and
    who last changed it are kept. The attribute template must be a property
    of the frame's own batch type (service-enforced). A batch takes its
    properties with it when deleted.
    """

    __tablename__ = "event_frame_properties"
    __table_args__ = (
        UniqueConstraint(
            "event_frame_id", "event_frame_attribute_template_id"
        ),
        CheckConstraint(
            "(value IS NOT NULL) + (lookup_value_id IS NOT NULL) = 1",
            name="value_xor_lookup_value_id",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    event_frame_id: Mapped[int] = mapped_column(
        ForeignKey("event_frames.id"), index=True
    )
    event_frame_attribute_template_id: Mapped[int] = mapped_column(
        ForeignKey("event_frame_attribute_templates.id"), index=True
    )
    value: Mapped[float | None] = mapped_column()
    # RESTRICT: an option a batch was given can't be deleted from its list.
    lookup_value_id: Mapped[int | None] = mapped_column(
        ForeignKey("lookup_values.id", ondelete="RESTRICT"), index=True
    )
    # Who set it and who last changed it; see the same columns on TagValue.
    recorded_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )
    updated_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )

    event_frame: Mapped[EventFrame] = relationship(
        back_populates="properties"
    )
    event_frame_attribute_template: Mapped[EventFrameAttributeTemplate] = (
        relationship(back_populates="properties")
    )

    def __repr__(self) -> str:
        return (
            f"<EventFrameProperty event_frame_id={self.event_frame_id!r}"
            f" template_id={self.event_frame_attribute_template_id!r}>"
        )


class EventFrameAttribute(Base):
    """Wiring from an element to the tag backing one event frame attribute.

    Scoped to the ELEMENT, not to an individual frame (matching upstream
    BreweryPi): FV01 has one "Status" wiring, and every fermentation ever run
    on FV01 writes through it. That keeps one row per element+template instead
    of one per batch, and makes tag ownership unambiguous.

    It holds no value -- a frame's boundary defaults are written as readings
    (TagValues) on the linked tag at the frame's ``started_at``/``ended_at``.
    ``owns_tag`` records provenance: True when the app auto-created the tag
    (removed with the wiring, provided it has no readings), False when an
    existing tag was adopted by name (shared, so only the link is removed).
    """

    __tablename__ = "event_frame_attributes"
    __table_args__ = (
        UniqueConstraint("element_id", "event_frame_attribute_template_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    element_id: Mapped[int] = mapped_column(
        ForeignKey("elements.id"), index=True
    )
    event_frame_attribute_template_id: Mapped[int] = mapped_column(
        ForeignKey("event_frame_attribute_templates.id"), index=True
    )
    # RESTRICT: a tag can't be deleted out from under a wired attribute.
    tag_id: Mapped[int] = mapped_column(
        ForeignKey("tags.id", ondelete="RESTRICT"), index=True
    )
    owns_tag: Mapped[bool] = mapped_column(default=True)

    element: Mapped[Element] = relationship(
        back_populates="event_frame_attributes"
    )
    event_frame_attribute_template: Mapped[EventFrameAttributeTemplate] = (
        relationship(back_populates="event_frame_attributes")
    )
    tag: Mapped[Tag] = relationship(
        back_populates="event_frame_attributes",
        passive_deletes="all",
    )

    def __repr__(self) -> str:
        return (
            f"<EventFrameAttribute element_id={self.element_id!r}"
            f" tag_id={self.tag_id!r}>"
        )


#: The roles a membership can grant, least privileged first.
MEMBERSHIP_ROLES = ("operator", "admin")


class User(Base):
    """A person allowed to sign in.

    Identified by verified email: ``auth_subject`` (the identity provider's
    user id) is NULL until their first sign-in links it, and is matched
    alone after that. ``timezone`` (IANA), when set, overrides the site's
    zone for entry and display. ``is_active = False`` is how someone leaves
    without losing the record.
    """

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Stored lowercased by the service, so uniqueness is case-insensitive.
    email: Mapped[str] = mapped_column(String(255), unique=True)
    name: Mapped[str | None] = mapped_column(String(100))
    auth_subject: Mapped[str | None] = mapped_column(
        String(255), unique=True
    )
    timezone: Mapped[str | None] = mapped_column(String(64))
    is_superuser: Mapped[bool] = mapped_column(
        default=False, server_default=text("0")
    )
    is_active: Mapped[bool] = mapped_column(
        default=True, server_default=text("1")
    )

    memberships: Mapped[list[Membership]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return f"<User {self.email!r}>"


class Membership(Base):
    """One user's role in one enterprise.

    ``has_all_sites`` (default True) covers every site, including ones
    created later. When False the user sees only the sites listed in
    ``membership_sites`` -- an explicit flag rather than "no rows means all",
    so a site delete that empties the list fails closed instead of
    promoting the user to every site.
    """

    __tablename__ = "memberships"
    __table_args__ = (
        UniqueConstraint("user_id", "enterprise_id"),
        CheckConstraint(
            "role IN ('operator', 'admin')", name="role_is_known"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    enterprise_id: Mapped[int] = mapped_column(
        ForeignKey("enterprises.id"), index=True
    )
    role: Mapped[str] = mapped_column(String(8))
    has_all_sites: Mapped[bool] = mapped_column(
        default=True, server_default=text("1")
    )

    user: Mapped[User] = relationship(back_populates="memberships")
    enterprise: Mapped[Enterprise] = relationship(
        back_populates="memberships"
    )
    membership_sites: Mapped[list[MembershipSite]] = relationship(
        back_populates="membership",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return (
            f"<Membership user_id={self.user_id!r}"
            f" enterprise_id={self.enterprise_id!r} role={self.role!r}>"
        )


class MembershipSite(Base):
    """A site a restricted membership may see (same enterprise, enforced by
    the service)."""

    __tablename__ = "membership_sites"
    __table_args__ = (UniqueConstraint("membership_id", "site_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    membership_id: Mapped[int] = mapped_column(
        ForeignKey("memberships.id"), index=True
    )
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id"), index=True)

    membership: Mapped[Membership] = relationship(
        back_populates="membership_sites"
    )
    site: Mapped[Site] = relationship(back_populates="membership_sites")

    def __repr__(self) -> str:
        return (
            f"<MembershipSite membership_id={self.membership_id!r}"
            f" site_id={self.site_id!r}>"
        )
