from question_generation.workflow.nodes.common import failure, invoke
from question_generation.workflow.nodes.generation import generation_payload, generation_prompt
from question_generation.workflow.ports import WorkflowDependencies, WorkflowPolicy
from question_generation.workflow.state import QuestionWorkflowState
from schemas.question_generation import GeneratorOutput


def revision_node(dependencies: WorkflowDependencies, policy: WorkflowPolicy):
    async def revise(state: QuestionWorkflowState):
        index = state["index"]
        if state.get("validation_only"):
            return {
                "failure": failure(
                    "EXISTING_CANDIDATE_REQUIRES_EDIT",
                    "Saved candidate needs an explicit edit; no generator was called",
                    index,
                )
            }
        count = state["revisions"].get(str(index), 0)
        if count >= policy.max_revisions:
            return {
                "failure": failure(
                    "REVISION_LIMIT_EXCEEDED",
                    "Candidate did not pass within its revision limit",
                    index,
                )
            }
        response, error, calls = await invoke(
            dependencies.generator,
            "generator",
            generation_prompt(),
            generation_payload(state, revision=True),
            GeneratorOutput,
            state,
        )
        if error:
            return {"failure": error, "model_calls": calls}
        assert isinstance(response, GeneratorOutput)
        if response.status != "SUCCESS" or len(response.questions) != 1:
            return {
                "failure": failure(
                    "REVISION_FAILED", "Revision must return exactly one complete candidate", index
                ),
                "model_calls": calls,
            }
        questions = list(state["raw_questions"])
        questions[index] = response.questions[0]
        final = dict(state["final_validations"])
        final.pop(str(index), None)
        return {
            "raw_questions": questions,
            "revisions": {**state["revisions"], str(index): count + 1},
            "final_validations": final,
            "code_checks": None,
            "blind_result": None,
            "content_result": None,
            "issues": [],
            # The revised candidate has not reached the duplicate check yet.
            "duplicate_check": "NOT_RUN",
            "route": "code",
            "model_calls": calls,
        }

    return revise
