"""Contracts and commands of the knowledge session (issues #4, #8, #21, #26)."""

from __future__ import annotations

from gefi_model.adaptation.cli import COMMANDS as ADAPTATION
from gefi_model.adaptation.contracts import CONTRACTS as STUDY
from gefi_model.adaptation.evidence import ComparisonSupplement
from gefi_model.adaptation.improvement import ImprovementExperiment, ImprovementOutcome, RollbackManifest
from gefi_model.adaptation.portfolio import PortfolioDecision
from gefi_model.adaptation.proposals import ImprovementProposal
from gefi_model.adaptation.records import RoutingImport
from gefi_model.adapters.drive.cli import COMMANDS as DRIVE
from gefi_model.experience.contracts import Lesson
from gefi_model.knowledge.assembly import SpecialistAssembly
from gefi_model.knowledge.catalogue import SpecialistProfile
from gefi_model.knowledge.cli import COMMANDS as LIBRARY
from gefi_model.knowledge.contracts import CONTRACTS
from gefi_model.knowledge.library import SpecialistCard
from gefi_model.knowledge.offer import OfferEvidence, VersionTerms
from gefi_model.knowledge.package import KnowledgePackage, ProjectGrant, SlotList
from gefi_model.knowledge.pairing import PairDecision
from gefi_model.knowledge.products import ProductTerms
from gefi_model.knowledge.rights import RightsState
from gefi_model.knowledge.tabular import DatedView
from gefi_model.plugins import Plugin

WAVE_5 = (
    SpecialistProfile,
    DatedView,
    PortfolioDecision,
    ImprovementExperiment,
    ImprovementOutcome,
    RollbackManifest,
)
WAVE_6 = (
    SpecialistCard,
    SpecialistAssembly,
    ProductTerms,
    ComparisonSupplement,
    VersionTerms,
    OfferEvidence,
    ImprovementProposal,
)
WAVE_7 = (PairDecision, RightsState, RoutingImport)
WAVE_9 = (SlotList, ProjectGrant, KnowledgePackage)
PLUGIN = Plugin(
    name="knowledge",
    owner="knowledge",
    contracts=(*CONTRACTS, Lesson, *STUDY, *WAVE_5, *WAVE_6, *WAVE_7, *WAVE_9),
    commands=(*DRIVE, *ADAPTATION, *LIBRARY),
)
