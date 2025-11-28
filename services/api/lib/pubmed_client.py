import httpx
import asyncio
from typing import Optional
import xml.etree.ElementTree as ET

# NCBI IdConverter API
ID_CONVERTER_URL = "https://pmc.ncbi.nlm.nih.gov/tools/idconv/api/v1/articles/"
# Europe PMC API
EUROPE_PMC_BASE_URL = "https://www.ebi.ac.uk/europepmc/webservices/rest"

# User-agent and email for NCBI compliance (should be configured via env vars ideally, setting defaults here)
TOOL_NAME = "ii-commons-agent"
EMAIL = "agent@ii.inc"  # Replace with actual email if available in env


async def resolve_pmid_to_pmcid(pmid: str) -> Optional[str]:
    """
    Resolve a PubMed ID (PMID) to a PubMed Central ID (PMCID).
    """
    pmid = str(pmid).strip()
    if pmid.lower().startswith('pmid:'):
        pmid = pmid[5:]

    params = {
        "tool": TOOL_NAME,
        "email": EMAIL,
        "ids": pmid,
        "format": "json"
    }

    async with httpx.AsyncClient(follow_redirects=True) as client:
        try:
            response = await client.get(ID_CONVERTER_URL, params=params, timeout=10.0)
            response.raise_for_status()
            data = response.json()

            if "records" in data and len(data["records"]) > 0:
                record = data["records"][0]
                return record.get("pmcid")
        except Exception as e:
            print(f"Error resolving PMID {pmid}: {e}")
            return None
    return None


async def fetch_pmc_xml(pmcid: str) -> Optional[str]:
    """
    Fetch the JATS XML content for a given PMCID from Europe PMC.
    """
    if not pmcid.upper().startswith("PMC"):
        pmcid = f"PMC{pmcid}"

    url = f"{EUROPE_PMC_BASE_URL}/{pmcid}/fullTextXML"

    async with httpx.AsyncClient(follow_redirects=True) as client:
        try:
            response = await client.get(url, timeout=30.0)
            response.raise_for_status()
            content = response.text
            # Basic check if it's valid XML
            if "<article" in content or "<pmc-articleset>" in content:
                return content
        except Exception as e:
            print(f"Error fetching XML for {pmcid}: {e}")
            return None
    return None


async def fetch_pmc_pdf_url(pmcid: str) -> Optional[str]:
    """
    Attempt to find a direct PDF URL for a PMCID using Europe PMC API.
    """
    if not pmcid.upper().startswith("PMC"):
        pmcid = f"PMC{pmcid}"

    url = f"{EUROPE_PMC_BASE_URL}/search"
    params = {
        "query": f"PMCID:{pmcid}",
        "resultType": "core",
        "format": "json"
    }

    async with httpx.AsyncClient(follow_redirects=True) as client:
        try:
            response = await client.get(url, params=params, timeout=10.0)
            response.raise_for_status()
            data = response.json()

            result_list = data.get("resultList", {}).get("result", [])
            if result_list:
                result = result_list[0]
                if "fullTextUrlList" in result:
                    for link in result["fullTextUrlList"].get("fullTextUrl", []):
                        if link.get("documentStyle") == "pdf" and link.get("availability") == "Open access":
                            return link.get("url")
                        # Fallback: check for any PDF
                        if link.get("documentStyle") == "pdf":
                            return link.get("url")

        except Exception as e:
            print(f"Error fetching PDF URL for {pmcid}: {e}")
            return None
    return None
