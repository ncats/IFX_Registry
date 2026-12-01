"""Built-in reusable derived dataset recipes."""

from ifx_registry.application.ports.derived_builds import DerivedRecipe
from ifx_registry.domain.models import DatasetId
from ifx_registry.infrastructure.recipes.ensembl_uniprot_isoforms import (
    EnsemblUniProtIsoformXrefsRecipe,
)
from ifx_registry.infrastructure.recipes.ncbi_gene_mappings import (
    NcbiHumanGeneIdentifierMappingsRecipe,
)
from ifx_registry.infrastructure.recipes.pubchem import (
    PubchemCidMolecularInfoRecipe,
    PubchemCompoundCidSetRecipe,
    PubchemCompoundRecordsRecipe,
)
from ifx_registry.infrastructure.recipes.pubchem_drugs import PubchemDrugCidSetRecipe
from ifx_registry.infrastructure.recipes.surechembl import (
    SurechemblPatentFamilyMentionsRecipe,
)
from ifx_registry.infrastructure.recipes.uniref100 import UniRef100MembershipsRecipe
from ifx_registry.infrastructure.recipes.unichem_drugs import UnichemDrugsMappingsRecipe


def built_in_recipes() -> tuple[DerivedRecipe, ...]:
    return (
        PubchemCompoundCidSetRecipe(),
        PubchemCompoundRecordsRecipe(),
        PubchemCidMolecularInfoRecipe(),
        PubchemDrugCidSetRecipe(),
        PubchemCompoundRecordsRecipe(
            cid_set_dataset=DatasetId("pubchem", "drug_compound_cid_set"),
            dataset=DatasetId("pubchem", "drug_compound_records"),
        ),
        PubchemCidMolecularInfoRecipe(
            records_dataset=DatasetId("pubchem", "drug_compound_records"),
            dataset=DatasetId("pubchem", "drug_cid_molecular_info"),
        ),
        NcbiHumanGeneIdentifierMappingsRecipe(),
        EnsemblUniProtIsoformXrefsRecipe(),
        UniRef100MembershipsRecipe(),
        SurechemblPatentFamilyMentionsRecipe(),
        UnichemDrugsMappingsRecipe(),
    )


__all__ = ["built_in_recipes"]
