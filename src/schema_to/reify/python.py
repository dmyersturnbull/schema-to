"""Reifier: Python AST → `.py` source bytes.

The output style is:

- `from <module> import <names>` collected from the declaration tree
- PEP 695 `type Name = ...` for `TypeAliasDef`
- `class Name(BaseModel):` for `ClassDef(style=PYDANTIC)`
- `class Name:` for plain `ClassDef`
- Fields as `name: Annotation` or `name: Annotation = default`
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import override

from schema_to.ast.python import (
    ClassDef,
    ClassStyle,
    EnumDef,
    FieldDef,
    FromImport,
    FunctionDef,
    Parameter,
    PythonDocString,
    PythonModule,
    PythonPackage,
    PythonTypeAnnotation,
    SimpleImport,
    TypeAliasDef,
    VarDef,
)
from schema_to.errors import ReificationError
from schema_to.io.sink import PythonArtifact
from schema_to.pipeline import Each, Flatten, Reducer, Reifier, Stage
from schema_to.result import Err, Ok, Result

__all__ = ["PythonPackageAssembler", "PythonPackageReifier", "PythonReifier"]

_INDENT = "    "


@dataclass(frozen=True, slots=True)
class PythonReifier(Reifier[PythonModule, PythonArtifact]):
    """Serialise a `PythonModule` AST to a single `.py` `Artifact`.

    The file is named after the module, which is the only name it could be:
    Two modules written side by side must differ, and only the module knows what it is of.
    """

    @override
    def apply(self, input: PythonModule) -> Result[Sequence[PythonArtifact]]:
        try:
            source = self._emit_module(input)
        except (TypeError, ValueError, AttributeError) as exc:
            return Err((ReificationError(str(exc)),))
        return Ok(
            [
                PythonArtifact(
                    artifact_id=f"{input.name}.py",
                    content=source.encode("utf-8"),
                    source_ids=input.source_ids,
                )
            ]
        )

    # ------------------------------------------------------------------
    # Module
    # ------------------------------------------------------------------

    def _emit_module(self, module: PythonModule) -> str:
        lines: list[str] = []

        if module.module_doc:
            lines += [f'"""{module.module_doc}"""', ""]

        for imp in module.imports:
            lines.append(self._emit_import(imp))
        if module.imports:
            lines.append("")

        for i, decl in enumerate(module.declarations):
            if i:
                lines.append("")
            lines += self._emit_decl(decl)

        lines.append("")
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Imports
    # ------------------------------------------------------------------

    def _emit_import(self, imp: SimpleImport | FromImport) -> str:
        if isinstance(imp, SimpleImport):
            return f"import {imp.module}" + (f" as {imp.alias}" if imp.alias else "")
        names = ", ".join(name + (f" as {alias}" if alias else "") for name, alias in imp.names)
        return f"from {imp.module} import {names}"

    # ------------------------------------------------------------------
    # Top-level declarations
    # ------------------------------------------------------------------

    def _emit_decl(
        self, decl: TypeAliasDef | ClassDef | FunctionDef | VarDef | EnumDef
    ) -> Sequence[str]:
        if isinstance(decl, TypeAliasDef):
            return self._emit_type_alias(decl)
        if isinstance(decl, FunctionDef):
            return self._emit_function(decl)
        if isinstance(decl, VarDef):
            return self._emit_var(decl)
        if isinstance(decl, EnumDef):
            return self._emit_enum(decl)
        return self._emit_class(decl)

    def _emit_function(self, decl: FunctionDef) -> Sequence[str]:
        lines: list[str] = []
        for dec in decl.decorators:
            mod = f"{dec.module}." if dec.module else ""
            lines.append(f"@{mod}{dec.name}")
        prefix = "async " if decl.is_async else ""
        params_str = self._emit_params(decl.parameters)
        ret = (
            f" -> {self._emit_annotation(decl.return_annotation)}" if decl.return_annotation else ""
        )
        lines.append(f"{prefix}def {decl.name}({params_str}){ret}:")
        body: list[str] = []
        if decl.doc:
            body += self._emit_docstring(decl.doc, indent=_INDENT)
        if decl.body:
            body += [f"{_INDENT}{ln}" if ln else "" for ln in decl.body]
        else:
            body.append(f"{_INDENT}...")
        lines += body
        return lines

    def _emit_params(self, params: Sequence[Parameter]) -> str:
        parts: list[str] = []
        kw_sep_inserted = False
        for p in params:
            if p.kind == "keyword_only" and not kw_sep_inserted:
                parts.append("*")
                kw_sep_inserted = True
            part = p.name
            if p.annotation:
                part += f": {self._emit_annotation(p.annotation)}"
            if p.default is not None:
                part += f" = {p.default}"
            parts.append(part)
        return ", ".join(parts)

    def _emit_var(self, decl: VarDef) -> Sequence[str]:
        ann = f": {self._emit_annotation(decl.annotation)}" if decl.annotation else ""
        return [f"{decl.name}{ann} = {decl.value}"]

    def _emit_type_alias(self, decl: TypeAliasDef) -> Sequence[str]:
        ann = self._emit_annotation(decl.annotation)
        lines: list[str] = []
        if decl.doc:
            lines += self._emit_docstring(decl.doc, indent="")
        lines.append(f"type {decl.name} = {ann}")
        return lines

    def _emit_class(self, decl: ClassDef) -> Sequence[str]:
        lines: list[str] = []

        # Decorators
        for dec in decl.decorators:
            mod = f"{dec.module}." if dec.module else ""
            lines.append(f"@{mod}{dec.name}")

        # Class header
        bases = self._class_bases(decl)
        base_str = f"({', '.join(bases)})" if bases else ""
        lines.append(f"class {decl.name}{base_str}:")

        body: list[str] = []
        # Style-specific config (Pydantic frozen)
        if decl.style == ClassStyle.PYDANTIC_FROZEN:
            body.extend([f"{_INDENT}model_config = ConfigDict(frozen=True)", ""])
        if decl.doc:
            body += self._emit_docstring(decl.doc, indent=_INDENT)
        for f in decl.fields:
            body += self._emit_field(f)
        for m in decl.methods:
            body.append("")
            body += [_INDENT + ln for ln in self._emit_method_stub(m)]
        for nested in decl.nested:
            body.append("")
            body += [_INDENT + ln for ln in self._emit_class(nested)]
        if not body:
            body.append(f"{_INDENT}pass")
        lines += body
        return lines

    def _class_bases(self, decl: ClassDef) -> Sequence[str]:
        style_bases: list[str] = []
        if decl.style in {ClassStyle.PYDANTIC, ClassStyle.PYDANTIC_FROZEN}:
            style_bases = ["BaseModel"]
        elif decl.style == ClassStyle.DATACLASS:
            pass  # decorator handles it
        elif decl.style == ClassStyle.FROZEN_DATACLASS:
            pass
        return style_bases + list(decl.bases)

    def _emit_enum(self, decl: EnumDef) -> Sequence[str]:
        lines = [f"class {decl.name}({decl.base}):"]
        body: list[str] = []
        if decl.doc:
            body += self._emit_docstring(decl.doc, indent=_INDENT)
        for m in decl.members:
            body.append(f"{_INDENT}{m.name} = {m.value}")
            if m.doc:
                body.append(f'{_INDENT}"""{m.doc}"""')
        if not body:
            body.append(f"{_INDENT}pass")
        lines += body
        return lines

    # ------------------------------------------------------------------
    # Fields
    # ------------------------------------------------------------------

    def _emit_field(self, f: FieldDef) -> Sequence[str]:
        ann = self._emit_annotation(f.annotation)
        line = f"{_INDENT}{f.name}: {ann}"
        if f.default is not None:
            line += f" = {f.default}"
        lines = [line]
        if f.doc:
            lines.append(f'{_INDENT}"""{f.doc}"""')
        return lines

    # ------------------------------------------------------------------
    # Type annotations
    # ------------------------------------------------------------------

    def _emit_annotation(self, ann: PythonTypeAnnotation) -> str:
        base = ann.name
        if ann.args:
            args_str = ", ".join(self._emit_annotation(a) for a in ann.args)
            base = f"{base}[{args_str}]"
        if ann.nullable:
            base = f"{base} | None"
        return base

    # ------------------------------------------------------------------
    # Docstrings
    # ------------------------------------------------------------------

    def _emit_docstring(self, doc: PythonDocString, indent: str) -> Sequence[str]:
        lines: list[str] = []
        text = doc.summary
        if doc.description:
            text += "\n\n" + doc.description
        if "\n" in text:
            lines.append(f'{indent}"""')
            lines.extend(
                f"{indent}{ln}" if ln.strip() else indent.rstrip() for ln in text.splitlines()
            )
            lines.append(f'{indent}"""')
        else:
            lines.append(f'{indent}"""{text}"""')
        return lines

    # ------------------------------------------------------------------
    # Method stubs (for abstract methods etc.)
    # ------------------------------------------------------------------

    # ruff:ignore[unused-method-parameter]  # Defined for overriding.
    def _emit_method_stub(self, m: FunctionDef) -> Sequence[str]:
        return ["pass"]


@dataclass(frozen=True, slots=True)
class PythonPackageAssembler(Reducer[PythonModule, PythonPackage]):
    """Collects the modules a run generated into the package they are written as."""

    @override
    def apply(self, input: Sequence[PythonModule]) -> Result[PythonPackage]:
        source_ids = tuple(dict.fromkeys(sid for module in input for sid in module.source_ids))
        return Ok(PythonPackage(modules=list(input), source_ids=source_ids))


@dataclass(frozen=True, slots=True)
class PythonPackageReifier(Reifier[PythonPackage, PythonArtifact]):
    """Serialises every module of a package, one `.py` artifact each.

    Attributes:
        modules: How each module is reified and the results concatenated.
            The default  is `PythonReifier` over the batch;
            a caller wanting a different per-module reifier composes one rather than subclassing this.
    """

    modules: Stage[Sequence[PythonModule], Sequence[PythonArtifact]] = field(
        default_factory=lambda: Each(PythonReifier()).then(Flatten())
    )

    @override
    def apply(self, input: PythonPackage) -> Result[Sequence[PythonArtifact]]:
        return self.modules.apply(input.modules)
