"""Demo scenario catalogue.

A scenario is a commanded-load schedule, optional *physical* faults of the
simulated plant, and optional scripted communication outages.  Scenarios never
change engine thresholds or scores: the engine observes the data it is given.
"""
from __future__ import annotations

from dataclasses import dataclass

from . import synthetic as syn
from .synthetic import Fault, PlantTrace

ORIGIN_SYNTHETIC = "synthetic"
ORIGIN_REAL = "real"


@dataclass(frozen=True)
class Scenario:
    id: str
    title: str
    title_en: str
    summary: str
    seed: int
    blocks: tuple[tuple[str, int], ...]
    faults: tuple[Fault, ...] = ()
    #: Scripted outages as ``(first_lost_row, first_delivered_row)``.
    outages: tuple[tuple[int, int], ...] = ()
    #: Rows after which a scripted checkpoint is saved.
    checkpoint_rows: tuple[int, ...] = ()
    operator_steps: tuple[str, ...] = ()
    origin: str = ORIGIN_SYNTHETIC

    @property
    def rows(self) -> int:
        return sum(count for _, count in self.blocks)

    def trace(self) -> PlantTrace:
        return syn.simulate(syn.tag_schedule(list(self.blocks)), seed=self.seed, faults=self.faults)

    def all_annotations(self) -> list[dict]:
        """Simulation ground truth: commanded blocks, faults and scripted outages."""
        notes: list[dict] = []
        position = 0
        for tag, count in self.blocks:
            notes.append({"start": position, "end": position + count, "kind": "command",
                          "label": tag, "supported": tag in syn.SUPPORTED_TAGS})
            position += count
        for fault in self.faults:
            notes.append({"start": fault.start, "end": fault.end, "kind": "plant_fault",
                          "label": fault.kind, "magnitude": fault.magnitude})
        for start, end in self.outages:
            notes.append({"start": start, "end": end, "kind": "scripted_outage",
                          "label": "communication outage"})
        return notes

    def describe(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "title_en": self.title_en,
            "summary": self.summary,
            "rows": self.rows,
            "seed": self.seed,
            "origin": self.origin,
            "sampling_interval": syn.SAMPLING_INTERVAL,
            "operator_steps": list(self.operator_steps),
            "annotations": self.all_annotations(),
        }


M, H, L, U = syn.TAG_MID, syn.TAG_HIGH, syn.TAG_LOW, syn.TAG_UNSEEN

SCENARIOS: dict[str, Scenario] = {s.id: s for s in (
    Scenario(
        id="normal",
        title="正常運転",
        title_en="Normal operation",
        summary="中負荷指令で定常運転する。構造的な変化は注入しない。",
        seed=1101,
        blocks=((M, 900),),
    ),
    Scenario(
        id="load_switch",
        title="正常な負荷・指令切替",
        title_en="Normal load and command switching",
        summary="支持済みの三つの負荷指令を切り替える。設備は健全で、指令に遅れて応答する。",
        seed=1102,
        blocks=((M, 240), (H, 240), (M, 180), (L, 240), (M, 300)),
    ),
    Scenario(
        id="unknown_tag_hold",
        title="未知タグによるHOLD",
        title_en="Unsupported command tag and HOLD",
        summary="参照期間に存在しない指令タグ MAINT_PURGE が入る。Phase 2 は代用判定を行わずHOLDとなる。",
        seed=1103,
        blocks=((M, 300), (U, 120), (M, 300), (H, 180)),
    ),
    Scenario(
        id="structural_deviation",
        title="構造的逸脱",
        title_en="Structural deviation",
        summary="部分閉塞を模擬し、圧力と流量の連動の向きを反転させる。各センサーの平均とばらつきは変えない。",
        seed=1104,
        blocks=((M, 1100),),
        faults=(Fault("coupling_break", 420, 780, 1.0),),
    ),
    Scenario(
        id="comm_loss",
        title="通信途絶と復旧",
        title_en="Communication outage and recovery",
        summary="設備からのフレームが二度途絶する。途絶中は観測不能であり、正常とは扱わない。",
        seed=1105,
        blocks=((M, 900),),
        outages=((300, 345), (600, 612)),
    ),
    Scenario(
        id="checkpoint_restart",
        title="保存・再起動・復元",
        title_en="Checkpoint, backend restart and restore",
        summary="途中でチェックポイントを保存し、バックエンドを再起動して復元する。累積逸脱台帳の連続性を確認する。",
        seed=1106,
        blocks=((M, 300), (H, 300), (M, 300)),
        checkpoint_rows=(360,),
        operator_steps=(
            "フレーム360で自動保存されるチェックポイントを確認する（手動保存も可能）。",
            "「バックエンド再起動」を押し、バックエンドのプロセスを置き換える（メモリ上の状態は失われる）。",
            "自動再接続後、SYSTEM INTEGRITY のチェックポイント一覧で「復元」を押す。",
            "「再生」で再開し、累積逸脱台帳の継続（非減少 ✓）と同一性指紋の一致を確認する。",
        ),
    ),
    Scenario(
        id="full_tour",
        title="総合デモ",
        title_en="Full tour",
        summary="指令切替、未知タグ、通信途絶、構造的逸脱を一本のストリームで順に示す。",
        seed=1107,
        blocks=((M, 240), (H, 180), (M, 180), (U, 90), (M, 660), (L, 150), (M, 300)),
        outages=((930, 970),),
        faults=(Fault("coupling_break", 1050, 1300, 1.0),),
    ),
)}

DEFAULT_SCENARIO = "full_tour"
