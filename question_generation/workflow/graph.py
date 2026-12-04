from langgraph.graph import END, START, StateGraph

from question_generation.workflow.nodes.evidence import evidence_nodes
from question_generation.workflow.nodes.generation import generation_node
from question_generation.workflow.nodes.result import advance, duplicate_node, finish
from question_generation.workflow.nodes.revision import revision_node
from question_generation.workflow.nodes.validation import validation_nodes
from question_generation.workflow.ports import WorkflowDependencies, WorkflowPolicy
from question_generation.workflow.routing import next_step
from question_generation.workflow.state import QuestionWorkflowState


def build_graph(dependencies: WorkflowDependencies, policy: WorkflowPolicy | None = None):
    policy = policy or WorkflowPolicy()
    load, supplement = evidence_nodes(dependencies, policy)
    code, blind, content = validation_nodes(dependencies)
    graph = StateGraph(QuestionWorkflowState)
    nodes = {
        "evidence": load,
        "supplement": supplement,
        "generate": generation_node(dependencies, policy),
        "code": code,
        "blind": blind,
        "content": content,
        "advance": advance,
        "revise": revision_node(dependencies, policy),
        "duplicates": duplicate_node(dependencies),
        "finish": finish,
    }
    for name, node in nodes.items():
        graph.add_node(name, node)
    graph.add_edge(START, "evidence")
    for name in nodes:
        if name != "finish":
            graph.add_conditional_edges(name, next_step, {key: key for key in nodes})
    graph.add_edge("finish", END)
    return graph.compile()
