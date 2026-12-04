from question_generation.workflow.state import QuestionWorkflowState


def next_step(state: QuestionWorkflowState) -> str:
    return "finish" if state.get("failure") else state["route"]
