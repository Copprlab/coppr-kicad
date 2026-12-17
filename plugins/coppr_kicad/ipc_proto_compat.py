"""KiCad 11.0 IPC protobuf compatibility layer for ``kicad-python`` (``kipy``).

During KiCad 11.0.0-rc1, the latest PyPI release of ``kicad-python`` is ``0.9.3``
which already includes ``library_types_pb2`` and ``library_commands_pb2``
(``AddLibraryTableEntry``, ``ReloadLibrary``, ``LoadAllLibraries``,
``GetLibraryStatuses``, ``PlaceFromLibraryResponse``) but predates four KiCad 11.0
messages (``GetDocumentModifiedState``, ``FocusOnItems``,
``PlaceFootprintFromLibrary``, ``PlaceSymbolFromLibrary``).

This module imports all native ``kipy.proto.*`` modules first, checks
``google.protobuf.descriptor_pool.Default()`` per symbol, and registers exact
wire-compatible descriptors ONLY for symbols missing from the installed
``kicad-python`` version. Once ``kicad-python >= 0.10.0`` is installed, every
message resolves directly to native ``kipy`` classes.
"""
from __future__ import annotations

import importlib
from dataclasses import dataclass
from typing import Any, Callable, Optional, Sequence

# Enum constants matching KiCad 11 api/proto/common/types/library_types.proto
# and api/proto/common/commands/editor_commands.proto
DMS_UNKNOWN = 0
DMS_UNMODIFIED = 1
DMS_MODIFIED = 2

LT_UNKNOWN = 0
LT_SYMBOL = 1
LT_FOOTPRINT = 2
LT_DESIGN_BLOCK = 3

LTS_UNKNOWN = 0
LTS_GLOBAL = 1
LTS_PROJECT = 2
LTS_BOTH = 3

LLS_UNKNOWN = 0
LLS_INVALID = 1
LLS_LOADING = 2
LLS_LOADED = 3
LLS_ERROR = 4

LCS_OK = 1
LCS_ALREADY_EXISTS = 4
KOT_SCH_SYMBOL = 35


@dataclass(frozen=True)
class KiCad11ProtoBundle:
    """Resolved protobuf message classes for KiCad 11 IPC commands."""

    GetDocumentModifiedState: Any
    GetDocumentModifiedStateResponse: Any
    FocusOnItems: Any
    LibraryTableEntry: Any
    LibraryCommandStatus: Any
    LibraryStatusEntry: Any
    AddLibraryTableEntry: Any
    ReloadLibrary: Any
    LoadAllLibraries: Any
    GetLibraryStatuses: Any
    LibraryStatusResponse: Any
    PlaceFromLibraryResponse: Any
    PlaceFootprintFromLibrary: Any
    PlaceSymbolFromLibrary: Any
    SchematicField: Any
    SchematicSymbolInstance: Any
    native_kipy: bool = False


_CACHED_BUNDLE: Optional[KiCad11ProtoBundle] = None


def _add_field(
    msg_proto: Any,
    name: str,
    number: int,
    field_type: int,
    *,
    label: int = 1,
    type_name: Optional[str] = None,
    proto3_optional: bool = False,
    oneof_index: Optional[int] = None,
) -> None:
    f = msg_proto.field.add()
    f.name = name
    f.number = number
    f.type = field_type
    f.label = label
    if type_name is not None:
        f.type_name = type_name
    if proto3_optional:
        f.proto3_optional = True
    if oneof_index is not None:
        f.oneof_index = oneof_index


def _pool_has(pool: Any, full_name: str) -> bool:
    try:
        pool.FindMessageTypeByName(full_name)
        return True
    except KeyError:
        return False


def _ensure_message(
    pool: Any,
    descriptor_pb2: Any,
    *,
    file_name: str,
    package: str,
    dependencies: Sequence[str],
    check_symbols: Sequence[str],
    builder: Callable[[Any], None],
) -> bool:
    """Register a dynamic proto file only if at least one of ``check_symbols`` is missing.

    Returns True if any symbol was dynamically registered, False if all already existed natively.
    """
    missing = [sym for sym in check_symbols if not _pool_has(pool, sym)]
    if not missing:
        return False
    fdp = descriptor_pb2.FileDescriptorProto()
    fdp.name = file_name
    fdp.package = package
    fdp.syntax = "proto3"
    fdp.dependency.extend(dependencies)
    builder(fdp)
    pool.Add(fdp)
    return True


def get_kicad11_protos() -> Optional[KiCad11ProtoBundle]:
    """Return KiCad 11 protobuf message classes (native ``kipy`` with per-symbol compat shim).

    Returns ``None`` when ``kipy`` / ``google.protobuf`` is unavailable.
    """
    global _CACHED_BUNDLE
    if _CACHED_BUNDLE is not None:
        return _CACHED_BUNDLE

    try:
        from google.protobuf import (  # type: ignore[import-not-found]
            any_pb2,
            descriptor_pb2,
            descriptor_pool,
            message_factory,
        )
        from kipy.proto.board import board_types_pb2  # type: ignore[import-not-found]
        from kipy.proto.common.types import base_types_pb2  # type: ignore[import-not-found]
    except Exception:
        return None

    # Pre-import all existing kipy proto modules so every native symbol is registered in Default() pool
    for mod_name in (
        "kipy.proto.common.types.library_types_pb2",
        "kipy.proto.common.commands.library_commands_pb2",
        "kipy.proto.common.commands.editor_commands_pb2",
        "kipy.proto.board.board_commands_pb2",
        "kipy.proto.schematic.schematic_types_pb2",
        "kipy.proto.schematic.schematic_commands_pb2",
    ):
        try:
            importlib.import_module(mod_name)
        except Exception:
            pass

    FDP = descriptor_pb2.FieldDescriptorProto
    OPT = FDP.LABEL_OPTIONAL
    REP = FDP.LABEL_REPEATED
    pool = descriptor_pool.Default()
    base_dep = base_types_pb2.DESCRIPTOR.name
    board_dep = board_types_pb2.DESCRIPTOR.name
    any_dep = any_pb2.DESCRIPTOR.name
    used_shim = False

    # 1. Library types (already native in kipy 0.9.3+; guarded for older kipy)
    lib_types_dep: Optional[str] = None
    if _pool_has(pool, "kiapi.common.types.LibraryTableEntry"):
        lib_types_dep = pool.FindMessageTypeByName("kiapi.common.types.LibraryTableEntry").file.name
    else:
        lib_types_dep = "coppr_compat/common/types/library_types.proto"

        def _build_lib_types(fdp: Any) -> None:
            lte = fdp.message_type.add()
            lte.name = "LibraryTableEntry"
            _add_field(lte, "nickname", 1, FDP.TYPE_STRING, label=OPT)
            _add_field(lte, "uri", 2, FDP.TYPE_STRING, label=OPT)
            _add_field(lte, "type", 3, FDP.TYPE_INT32, label=OPT)
            _add_field(lte, "scope", 4, FDP.TYPE_INT32, label=OPT)
            _add_field(lte, "description", 5, FDP.TYPE_STRING, label=OPT)
            _add_field(lte, "disabled", 7, FDP.TYPE_BOOL, label=OPT)
            _add_field(lte, "hidden", 8, FDP.TYPE_BOOL, label=OPT)
            _add_field(lte, "writable", 9, FDP.TYPE_BOOL, label=OPT)

            lse = fdp.message_type.add()
            lse.name = "LibraryStatusEntry"
            _add_field(lse, "entry", 1, FDP.TYPE_MESSAGE, label=OPT, type_name=".kiapi.common.types.LibraryTableEntry")
            _add_field(lse, "status", 2, FDP.TYPE_INT32, label=OPT)
            lse.oneof_decl.add().name = "_error_message"
            _add_field(lse, "error_message", 3, FDP.TYPE_STRING, label=OPT, proto3_optional=True, oneof_index=0)

            lcs = fdp.message_type.add()
            lcs.name = "LibraryCommandStatus"
            _add_field(lcs, "code", 1, FDP.TYPE_INT32, label=OPT)
            lcs.oneof_decl.add().name = "_error_message"
            _add_field(lcs, "error_message", 2, FDP.TYPE_STRING, label=OPT, proto3_optional=True, oneof_index=0)

        used_shim |= _ensure_message(
            pool,
            descriptor_pb2,
            file_name=lib_types_dep,
            package="kiapi.common.types",
            dependencies=[],
            check_symbols=[
                "kiapi.common.types.LibraryTableEntry",
                "kiapi.common.types.LibraryStatusEntry",
                "kiapi.common.types.LibraryCommandStatus",
            ],
            builder=_build_lib_types,
        )

    # 2. Library commands (already native in kipy 0.9.3+; guarded for older kipy)
    def _build_lib_cmds(fdp: Any) -> None:
        if not _pool_has(pool, "kiapi.common.commands.AddLibraryTableEntry"):
            m = fdp.message_type.add()
            m.name = "AddLibraryTableEntry"
            _add_field(m, "entry", 1, FDP.TYPE_MESSAGE, label=OPT, type_name=".kiapi.common.types.LibraryTableEntry")
            _add_field(m, "scope", 2, FDP.TYPE_INT32, label=OPT)
        if not _pool_has(pool, "kiapi.common.commands.ReloadLibrary"):
            m = fdp.message_type.add()
            m.name = "ReloadLibrary"
            _add_field(m, "type", 1, FDP.TYPE_INT32, label=OPT)
            _add_field(m, "scope", 2, FDP.TYPE_INT32, label=OPT)
            _add_field(m, "nickname", 3, FDP.TYPE_STRING, label=REP)
        if not _pool_has(pool, "kiapi.common.commands.LoadAllLibraries"):
            m = fdp.message_type.add()
            m.name = "LoadAllLibraries"
            _add_field(m, "type", 1, FDP.TYPE_INT32, label=REP)
        if not _pool_has(pool, "kiapi.common.commands.GetLibraryStatuses"):
            m = fdp.message_type.add()
            m.name = "GetLibraryStatuses"
            _add_field(m, "types", 1, FDP.TYPE_INT32, label=REP)
            _add_field(m, "scope", 2, FDP.TYPE_INT32, label=OPT)
        if not _pool_has(pool, "kiapi.common.commands.LibraryStatusResponse"):
            m = fdp.message_type.add()
            m.name = "LibraryStatusResponse"
            _add_field(m, "libraries", 1, FDP.TYPE_MESSAGE, label=REP, type_name=".kiapi.common.types.LibraryStatusEntry")
        if not _pool_has(pool, "kiapi.common.commands.PlaceFromLibraryResponse"):
            m = fdp.message_type.add()
            m.name = "PlaceFromLibraryResponse"
            _add_field(m, "header", 1, FDP.TYPE_MESSAGE, label=OPT, type_name=".kiapi.common.types.ItemHeader")
            _add_field(m, "item", 2, FDP.TYPE_MESSAGE, label=OPT, type_name=".google.protobuf.Any")

    used_shim |= _ensure_message(
        pool,
        descriptor_pb2,
        file_name="coppr_compat/common/commands/library_commands_v11.proto",
        package="kiapi.common.commands",
        dependencies=[base_dep, any_dep, lib_types_dep],
        check_symbols=[
            "kiapi.common.commands.AddLibraryTableEntry",
            "kiapi.common.commands.ReloadLibrary",
            "kiapi.common.commands.LoadAllLibraries",
            "kiapi.common.commands.GetLibraryStatuses",
            "kiapi.common.commands.LibraryStatusResponse",
            "kiapi.common.commands.PlaceFromLibraryResponse",
        ],
        builder=_build_lib_cmds,
    )

    # 3. KiCad 11 Editor commands missing in kipy 0.9.3: GetDocumentModifiedState + FocusOnItems
    def _build_editor_v11(fdp: Any) -> None:
        if not _pool_has(pool, "kiapi.common.commands.GetDocumentModifiedState"):
            m = fdp.message_type.add()
            m.name = "GetDocumentModifiedState"
            _add_field(m, "document", 1, FDP.TYPE_MESSAGE, label=OPT, type_name=".kiapi.common.types.DocumentSpecifier")
        if not _pool_has(pool, "kiapi.common.commands.GetDocumentModifiedStateResponse"):
            m = fdp.message_type.add()
            m.name = "GetDocumentModifiedStateResponse"
            _add_field(m, "state", 1, FDP.TYPE_INT32, label=OPT)
        if not _pool_has(pool, "kiapi.common.commands.FocusOnItems"):
            m = fdp.message_type.add()
            m.name = "FocusOnItems"
            _add_field(m, "document", 1, FDP.TYPE_MESSAGE, label=OPT, type_name=".kiapi.common.types.DocumentSpecifier")
            _add_field(m, "items", 2, FDP.TYPE_MESSAGE, label=REP, type_name=".kiapi.common.types.KIID")
            m.oneof_decl.add().name = "_margin"
            _add_field(
                m,
                "margin",
                3,
                FDP.TYPE_MESSAGE,
                label=OPT,
                type_name=".kiapi.common.types.Distance",
                proto3_optional=True,
                oneof_index=0,
            )

    used_shim |= _ensure_message(
        pool,
        descriptor_pb2,
        file_name="coppr_compat/common/commands/editor_commands_v11.proto",
        package="kiapi.common.commands",
        dependencies=[base_dep],
        check_symbols=[
            "kiapi.common.commands.GetDocumentModifiedState",
            "kiapi.common.commands.GetDocumentModifiedStateResponse",
            "kiapi.common.commands.FocusOnItems",
        ],
        builder=_build_editor_v11,
    )

    # 4. KiCad 11 Board command missing in kipy 0.9.3: PlaceFootprintFromLibrary
    def _build_board_v11(fdp: Any) -> None:
        m = fdp.message_type.add()
        m.name = "PlaceFootprintFromLibrary"
        _add_field(m, "header", 1, FDP.TYPE_MESSAGE, label=OPT, type_name=".kiapi.common.types.ItemHeader")
        _add_field(m, "lib_id", 2, FDP.TYPE_MESSAGE, label=OPT, type_name=".kiapi.common.types.LibraryIdentifier")
        _add_field(m, "position", 3, FDP.TYPE_MESSAGE, label=OPT, type_name=".kiapi.common.types.Vector2")
        m.oneof_decl.add().name = "_orientation"
        _add_field(
            m,
            "orientation",
            4,
            FDP.TYPE_MESSAGE,
            label=OPT,
            type_name=".kiapi.common.types.Angle",
            proto3_optional=True,
            oneof_index=0,
        )
        m.oneof_decl.add().name = "_layer"
        _add_field(
            m,
            "layer",
            5,
            FDP.TYPE_ENUM,
            label=OPT,
            type_name=".kiapi.board.types.BoardLayer",
            proto3_optional=True,
            oneof_index=1,
        )

    used_shim |= _ensure_message(
        pool,
        descriptor_pb2,
        file_name="coppr_compat/board/board_commands_v11.proto",
        package="kiapi.board.commands",
        dependencies=[base_dep, board_dep],
        check_symbols=["kiapi.board.commands.PlaceFootprintFromLibrary"],
        builder=_build_board_v11,
    )

    # 5. KiCad 11 Schematic types & command missing in kipy 0.9.3: SchematicField, SchematicSymbolInstance, PlaceSymbolFromLibrary
    def _build_sch_types_v11(fdp: Any) -> None:
        if not _pool_has(pool, "kiapi.schematic.types.SchematicField"):
            sf = fdp.message_type.add()
            sf.name = "SchematicField"
            _add_field(sf, "name", 2, FDP.TYPE_STRING, label=OPT)
            _add_field(sf, "text", 3, FDP.TYPE_MESSAGE, label=OPT, type_name=".kiapi.common.types.Text")
            _add_field(sf, "visible", 4, FDP.TYPE_BOOL, label=OPT)
            _add_field(sf, "show_name", 5, FDP.TYPE_BOOL, label=OPT)
            _add_field(sf, "allow_auto_place", 6, FDP.TYPE_BOOL, label=OPT)
            _add_field(sf, "is_private", 7, FDP.TYPE_BOOL, label=OPT)
        if not _pool_has(pool, "kiapi.schematic.types.SchematicSymbolInstance"):
            ssi = fdp.message_type.add()
            ssi.name = "SchematicSymbolInstance"
            _add_field(ssi, "id", 1, FDP.TYPE_MESSAGE, label=OPT, type_name=".kiapi.common.types.KIID")
            _add_field(ssi, "path", 2, FDP.TYPE_MESSAGE, label=OPT, type_name=".kiapi.common.types.SheetPath")
            _add_field(ssi, "position", 3, FDP.TYPE_MESSAGE, label=OPT, type_name=".kiapi.common.types.Vector2")
            _add_field(
                ssi,
                "reference_field",
                7,
                FDP.TYPE_MESSAGE,
                label=OPT,
                type_name=".kiapi.schematic.types.SchematicField",
            )
            _add_field(
                ssi,
                "value_field",
                8,
                FDP.TYPE_MESSAGE,
                label=OPT,
                type_name=".kiapi.schematic.types.SchematicField",
            )

    used_shim |= _ensure_message(
        pool,
        descriptor_pb2,
        file_name="coppr_compat/schematic/schematic_types_v11.proto",
        package="kiapi.schematic.types",
        dependencies=[base_dep],
        check_symbols=[
            "kiapi.schematic.types.SchematicField",
            "kiapi.schematic.types.SchematicSymbolInstance",
        ],
        builder=_build_sch_types_v11,
    )

    def _build_sch_v11(fdp: Any) -> None:
        m = fdp.message_type.add()
        m.name = "PlaceSymbolFromLibrary"
        _add_field(m, "header", 1, FDP.TYPE_MESSAGE, label=OPT, type_name=".kiapi.common.types.ItemHeader")
        _add_field(m, "lib_id", 2, FDP.TYPE_MESSAGE, label=OPT, type_name=".kiapi.common.types.LibraryIdentifier")
        _add_field(m, "position", 3, FDP.TYPE_MESSAGE, label=OPT, type_name=".kiapi.common.types.Vector2")
        m.oneof_decl.add().name = "_reference"
        _add_field(m, "reference", 6, FDP.TYPE_STRING, label=OPT, proto3_optional=True, oneof_index=0)

    used_shim |= _ensure_message(
        pool,
        descriptor_pb2,
        file_name="coppr_compat/schematic/schematic_commands_v11.proto",
        package="kiapi.schematic.commands",
        dependencies=[base_dep],
        check_symbols=["kiapi.schematic.commands.PlaceSymbolFromLibrary"],
        builder=_build_sch_v11,
    )

    def _cls(full_name: str) -> Any:
        return message_factory.GetMessageClass(pool.FindMessageTypeByName(full_name))

    _CACHED_BUNDLE = KiCad11ProtoBundle(
        GetDocumentModifiedState=_cls("kiapi.common.commands.GetDocumentModifiedState"),
        GetDocumentModifiedStateResponse=_cls("kiapi.common.commands.GetDocumentModifiedStateResponse"),
        FocusOnItems=_cls("kiapi.common.commands.FocusOnItems"),
        LibraryTableEntry=_cls("kiapi.common.types.LibraryTableEntry"),
        LibraryCommandStatus=_cls("kiapi.common.types.LibraryCommandStatus"),
        LibraryStatusEntry=_cls("kiapi.common.types.LibraryStatusEntry"),
        AddLibraryTableEntry=_cls("kiapi.common.commands.AddLibraryTableEntry"),
        ReloadLibrary=_cls("kiapi.common.commands.ReloadLibrary"),
        LoadAllLibraries=_cls("kiapi.common.commands.LoadAllLibraries"),
        GetLibraryStatuses=_cls("kiapi.common.commands.GetLibraryStatuses"),
        LibraryStatusResponse=_cls("kiapi.common.commands.LibraryStatusResponse"),
        PlaceFromLibraryResponse=_cls("kiapi.common.commands.PlaceFromLibraryResponse"),
        PlaceFootprintFromLibrary=_cls("kiapi.board.commands.PlaceFootprintFromLibrary"),
        PlaceSymbolFromLibrary=_cls("kiapi.schematic.commands.PlaceSymbolFromLibrary"),
        SchematicField=_cls("kiapi.schematic.types.SchematicField"),
        SchematicSymbolInstance=_cls("kiapi.schematic.types.SchematicSymbolInstance"),
        native_kipy=not used_shim,
    )
    return _CACHED_BUNDLE
