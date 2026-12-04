from question_generation.workflow.nodes.common import failure
from question_generation.workflow.ports import WorkflowDependencies, WorkflowPolicy
from question_generation.workflow.state import QuestionWorkflowState
from schemas.question_generation import GenerationRequest, SourceDocument


def _validated_documents(documents, request, policy):
    if not documents:
        raise ValueError("INSUFFICIENT_EVIDENCE")
    validated = [SourceDocument.model_validate(doc) for doc in documents]
    ids = [doc.sourceId for doc in validated]
    if len(ids) > 10 or len(ids) != len(set(ids)):
        raise ValueError("INVALID_EVIDENCE")
    if any(not doc.approved or doc.sourceId not in request.allowedSourceIds for doc in validated):
        raise ValueError("EVIDENCE_NOT_ALLOWED")
    if sum(len(doc.text) for doc in validated) > policy.max_evidence_characters:
        raise ValueError("EVIDENCE_LIMIT_EXCEEDED")
    return validated


def evidence_nodes(dependencies: WorkflowDependencies, policy: WorkflowPolicy):
    async def load(state: QuestionWorkflowState):
        request = GenerationRequest.model_validate(state["request"])
        try:
            documents = _validated_documents(
                await dependencies.evidence.load(request), request, policy
            )
        except Exception as exc:
            code = getattr(exc, "code", "EVIDENCE_ERROR")
            known = {
                "INSUFFICIENT_EVIDENCE",
                "INVALID_EVIDENCE",
                "EVIDENCE_NOT_ALLOWED",
                "EVIDENCE_LIMIT_EXCEEDED",
            }
            if type(exc) is ValueError and str(exc) in known:
                code = str(exc)
            if code == "INSUFFICIENT_EVIDENCE" and policy.max_evidence_supplements:
                return {"route": "supplement", "documents": []}
            return {"failure": failure(code, "Approved evidence could not be loaded")}
        return {
            "documents": [doc.model_dump(mode="json") for doc in documents],
            "request": request.model_copy(update={"sourceDocuments": documents}).model_dump(
                mode="json"
            ),
            "route": "code" if state.get("validation_only") else "generate",
        }

    async def supplement(state: QuestionWorkflowState):
        count = state.get("supplements", 0)
        if count >= policy.max_evidence_supplements:
            return {
                "failure": failure("INSUFFICIENT_EVIDENCE", "Evidence supplement limit reached")
            }
        request = GenerationRequest.model_validate(state["request"])
        current = [SourceDocument.model_validate(doc) for doc in state.get("documents", [])]
        try:
            extra = await dependencies.evidence.supplement(request, current)
            if not extra:
                return {
                    "failure": failure("INSUFFICIENT_EVIDENCE", "No extra approved evidence exists")
                }
            documents = _validated_documents([*current, *extra], request, policy)
        except Exception as exc:
            code = getattr(exc, "code", "EVIDENCE_ERROR")
            return {"failure": failure(code, "Approved evidence supplementation failed")}
        return {
            "documents": [doc.model_dump(mode="json") for doc in documents],
            "request": request.model_copy(update={"sourceDocuments": documents}).model_dump(
                mode="json"
            ),
            "supplements": count + 1,
            "route": "code" if state.get("validation_only") else "generate",
        }

    return load, supplement
