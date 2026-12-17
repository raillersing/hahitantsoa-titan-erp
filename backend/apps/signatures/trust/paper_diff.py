"""Restricted pyHanko form rule for the first invisible paper seal."""

from pyhanko.pdf_utils import generic
from pyhanko.sign.diff_analysis import ModificationLevel, StandardDiffPolicy, SuspiciousModification
from pyhanko.sign.diff_analysis.commons import compare_dicts
from pyhanko.sign.diff_analysis.form_rules_api import (
    FieldComparisonContext,
    FieldComparisonSpec,
    FormUpdate,
    FormUpdatingRule,
)
from pyhanko.sign.diff_analysis.policies import DEFAULT_DIFF_POLICY
from pyhanko.sign.diff_analysis.rules.form_field_rules import (
    SigFieldCreationRule,
    SigFieldModificationRule,
)


class FirstPaperSealFormRule(FormUpdatingRule):
    def __init__(self, field_name: str):
        super().__init__(field_rules=[])
        self.field_name = field_name

    def apply(self, old, new):
        form_ref = new.root.raw_get("/AcroForm")
        form = form_ref.get_object()
        if (
            not isinstance(form, generic.DictionaryObject)
            or set(form) != {"/Fields", "/SigFlags"}
            or form.get("/SigFlags") != 3
        ):
            raise SuspiciousModification("Unexpected first seal form structure")
        fields_ref = form.raw_get("/Fields")
        fields = fields_ref.get_object()
        if not isinstance(fields, generic.ArrayObject) or len(fields) != 1:
            raise SuspiciousModification("The first seal must add exactly one field")
        field_ref = fields.raw_get(0)
        if not isinstance(field_ref, generic.IndirectObject) or not old.is_ref_unassignable(
            field_ref.reference
        ):
            raise SuspiciousModification("The first seal field must be indirect")
        field = field_ref.get_object()
        rect = field.get("/Rect")
        if (
            not isinstance(field, generic.DictionaryObject)
            or set(field) - {"/FT", "/T", "/Type", "/Subtype", "/Rect", "/F", "/P", "/V"}
            or field.get("/T") != self.field_name
            or field.get("/FT") != "/Sig"
            or field.get("/Subtype") != "/Widget"
            or not isinstance(rect, generic.ArrayObject)
            or list(rect) != [0, 0, 0, 0]
        ):
            raise SuspiciousModification("Unexpected first seal widget")
        page_ref = field.raw_get("/P")
        if not isinstance(page_ref, generic.IndirectObject):
            raise SuspiciousModification("The seal must attach to an existing page")
        prior_page = old.get_object(page_ref.reference)
        current_page = new.get_object(page_ref.reference)
        before = prior_page.get("/Annots", generic.ArrayObject())
        after = current_page.get("/Annots", generic.ArrayObject())
        if (
            not isinstance(before, generic.ArrayObject)
            or not isinstance(after, generic.ArrayObject)
            or list(after) != [*before, field_ref]
        ):
            raise SuspiciousModification("Existing annotations must retain their order")
        for obj in (form_ref, fields_ref):
            if isinstance(obj, generic.IndirectObject):
                if not old.is_ref_unassignable(obj.reference):
                    raise SuspiciousModification("The first seal reuses an existing reference")
                yield ModificationLevel.LTA_UPDATES, FormUpdate(updated_ref=obj.reference)
        context = FieldComparisonContext(
            field_specs={
                self.field_name: FieldComparisonSpec("/Sig", None, field_ref.reference, None)
            },
            old=old,
            new=new,
        )

        yield from SigFieldCreationRule().apply(context)
        yield from SigFieldModificationRule().apply(context)


def review_paper_seal_delta(reader, base_revision: int, field_name: str):
    # pyHanko 0.38.2 requires a dictionary in the old AcroForm comparison.
    # Use its existing object and widget checks with a narrow creation rule
    # only when the original catalog has no form at all.
    old = reader.get_historical_resolver(base_revision)
    policy = DEFAULT_DIFF_POLICY
    if "/AcroForm" not in old.root:
        newest = reader.get_historical_resolver(base_revision + 1)
        compare_dicts(old.root, newest.root, frozenset({"/AcroForm", "/Extensions", "/Version"}))
        policy = StandardDiffPolicy(
            global_rules=DEFAULT_DIFF_POLICY.global_rules,
            form_rule=FirstPaperSealFormRule(field_name),
        )
    return policy.review_file(reader, base_revision)
