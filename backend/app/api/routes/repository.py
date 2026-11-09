"""
API Routes - Repository Analysis
POST /api/v1/analyze-repository
"""

from fastapi import APIRouter, HTTPException
from app.modules.architecture_recovery.ast_parser import ArchitectureRecoveryPipeline
from app.schemas.models import AnalyzeRepositoryRequest
from app.services.repository_source import RepositorySourceError, resolve_repository_source

router = APIRouter()
recovery_pipeline = ArchitectureRecoveryPipeline()


@router.post("/analyze-repository", response_model=dict)
async def analyze_repository(request: AnalyzeRepositoryRequest):
    """
    Analyze a repository and extract the current architecture graph (G_C).
    """
    try:
        repo_path = resolve_repository_source(request.repo_path)
        result = recovery_pipeline.analyze_repository(
            repo_path, request.language
        )
        result["source_input"] = request.repo_path
        return result
    except RepositorySourceError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Repository analysis failed: {str(e)}")
