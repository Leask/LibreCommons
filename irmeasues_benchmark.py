import json
import os
import argparse
import logging
import ir_datasets
from langchain import hub
from langchain.chat_models import init_chat_model
from openevals.llm import create_llm_as_judge
from openevals.prompts import RAG_HELPFULNESS_PROMPT
from openevals.prompts import CORRECTNESS_PROMPT
from bin.fusion import query as query
# import ir_measures
# from ir_measures import nDCG, P, Judged

#qrels = ir_measures.read_trec_qrels('path/to/qrels')
#run = ir_measures.read_trec_run('path/to/run')
# ir_measures.calc_aggregate([nDCG@10, P@5, P(rel=2)@5, Judged@10], qrels, run)

# --- Configuration ---
# Consider moving these to environment variables or a config file
OPENAI_API_BASE = os.getenv("OPENAI_API_BASE", "http://0.0.0.0:4000")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "dummy_key_for_local") # Use a placeholder if key is not needed locally
RAG_MODEL_NAME = "gpt-4o"
JUDGE_MODEL_NAME = "openai:o3-mini" # Assuming format includes provider
DEFAULT_OUTPUT_FILENAME = "searchres.json"
DEFAULT_QUERY_LIMIT = 10
IR_RESULT_LIMIT = 2 # Number of results to keep from IR step
QRELS_READ_LIMIT = 10000 # Limit the number of qrels records to read

# --- Logging Setup ---
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# Set OpenAI environment variables
os.environ["OPENAI_API_KEY"] = OPENAI_API_KEY
if OPENAI_API_BASE:
    os.environ["OPENAI_API_BASE"] = OPENAI_API_BASE


def run_ir(dataset_name: str, output_filename: str, limit: int = DEFAULT_QUERY_LIMIT, top_k: int = IR_RESULT_LIMIT):
    """
    Runs the Information Retrieval (IR) benchmark on the specified dataset and saves the results.

    Args:
        dataset_name: The name of the ir_datasets dataset to use.
        output_filename: The path to the output JSON file.
        limit: The maximum number of queries to process.
        top_k: The number of top results to keep for each query.
    """
    logger.info(f"Loading dataset: {dataset_name}")
    try:
        dataset = ir_datasets.load(dataset_name)
    except Exception as e:
        logger.error(f"Error loading dataset {dataset_name}: {e}")
        return

    query_result = []
    logger.info(f"Processing queries (limit: {limit}, keeping top {top_k})...")

    # Select the appropriate query iterator based on the dataset
    # TODO: Consider a more robust way to handle different dataset structures if needed
    if dataset_name in ["beir/nq", "beir/msmarco"]:
        query_iterator = dataset.queries_iter()
    else:
        # This case should ideally be prevented by argparse choices, but added for safety
        logger.error(f"Error: Unsupported dataset '{dataset_name}'.")
        return

    processed_count = 0
    for idx, q in enumerate(query_iterator):
        if processed_count >= limit:
            logger.info(f"Reached query limit ({limit}).")
            break
        logger.info(f"Processing query {idx + 1} (ID: {q.query_id}): {q.text[:100]}...") # Log truncated query
        try:
            # Assuming query() returns a list of results like [{"text": ...}, ...]
            m_res = query(q.text)
            # Ensure m_res is a list before slicing
            if isinstance(m_res, list):
                item = {"q": q.text, "q_id": q.query_id, "result": m_res[:top_k]}
                query_result.append(item)
                processed_count += 1
            else:
                logger.warning(f"Unexpected result type from fusion.query for query {q.query_id}. Expected list, got {type(m_res)}. Skipping.")
                continue
        except Exception as e:
            logger.error(f"Error processing query {q.query_id}: {e}", exc_info=True) # Log traceback
            # Optionally skip this query or handle the error differently
            continue

    logger.info(f"Saving {len(query_result)} IR results to {output_filename}...")
    json_object = json.dumps(query_result, indent=2)
    try:
        with open(output_filename, "w") as f:
            f.write(json_object)
        logger.info("IR results saved successfully.")
    except IOError as e:
        logger.error(f"Error writing IR results to file {output_filename}: {e}")


def run_rag(dataset_name: str, input_filename: str, output_filename: str, use_context: bool = True):
    """
    Runs the RAG benchmark using results from an input file.

    Args:
        dataset_name: The name of the ir_datasets dataset to load qrels from.
        input_filename: Path to the JSON file containing IR results (from run_ir).
        output_filename: Path to the output file for RAG results.
        use_context: If True, provide retrieved context to the LLM. If False, ask the question directly.
    """
    logger.info(f"Running RAG benchmark using input: {input_filename}, output: {output_filename}, use_context: {use_context}")

    try:
        llm = init_chat_model(RAG_MODEL_NAME, model_provider="openai")
        prompt = hub.pull("rlm/rag-prompt")
    except Exception as e:
        logger.error(f"Failed to initialize LLM or load prompt: {e}", exc_info=True)
        return

    logger.info(f"Loading dataset docstore: {dataset_name}")
    try:
        dataset = ir_datasets.load(dataset_name)
        docstore = dataset.docs_store()
    except Exception as e:
        logger.error(f"Error loading dataset {dataset_name}: {e}")
        return

    logger.info("Loading relevant documents (qrels)...")
    map_qid_doc = {}
    # Consider optimizing this if dataset is very large and only a subset of input_filename queries are needed
    # Also, clarify if loading *all* relevant docs is the intended reference for judging later
    qrels_count = 0
    try:
        for qrel in dataset.qrels_iter():
            if qrels_count >= QRELS_READ_LIMIT:
                logger.info(f"Reached qrels read limit ({QRELS_READ_LIMIT}).")
                break
            qrels_count += 1
            if qrel.relevance >= 1: # Assuming relevance >= 1 means relevant
                doc = docstore.get(qrel.doc_id)
                if doc: # Check if doc exists
                    text = doc.text
                    if qrel.query_id not in map_qid_doc:
                        map_qid_doc[qrel.query_id] = [text]
                    else:
                        map_qid_doc[qrel.query_id].append(text)
                else:
                    logger.warning(f"Document ID {qrel.doc_id} not found in docstore for query ID {qrel.query_id}.")
    except Exception as e:
        logger.error(f"Error loading qrels or documents: {e}", exc_info=True)
        return
    logger.info(f"Loaded relevant documents for {len(map_qid_doc)} queries.")


    qa_rag_result = []
    try:
        with open(input_filename, 'r') as f:
            data = json.load(f)
    except FileNotFoundError:
        logger.error(f"Input file not found: {input_filename}")
        return
    except json.JSONDecodeError:
        logger.error(f"Error decoding JSON from file: {input_filename}")
        return
    except Exception as e:
        logger.error(f"Error reading input file {input_filename}: {e}", exc_info=True)
        return

    logger.info(f"Generating RAG answers for {len(data)} queries...")
    for idx, item in enumerate(data):
        question = item.get("q")
        qid = item.get("q_id")
        results = item.get("result", []) # Default to empty list if 'result' key is missing

        if not question or not qid:
            logger.warning(f"Skipping item {idx+1} due to missing 'q' or 'q_id'.")
            continue

        # Check if we have reference documents for this query ID
        refdocs = map_qid_doc.get(qid, [])
        if not refdocs:
             logger.warning(f"No reference documents found for query ID {qid}. Using empty reference.")
             ref_docs_content = "" # Or handle as an error, depending on requirements
        else:
             ref_docs_content = "\n\n".join(doc for doc in refdocs)


        docs = []
        for r in results:
            # Ensure 'text' key exists in each result item
            if "text" in r:
                docs.append(r["text"])
            else:
                logger.warning(f"Result item for query ID {qid} is missing 'text' key: {r}")
        docs_content = "\n\n".join(doc for doc in docs)

        logger.info(f"Generating answer for query {idx + 1}/{len(data)} (ID: {qid})...")
        try:
            if use_context:
                # Use the RAG prompt with context
                messages = prompt.invoke({"question": question, "context": docs_content})
                response = llm.invoke(messages)
                answer = response.content
                logger.debug(f"Generated answer WITH context for {qid}: {answer[:100]}...")
            else:
                # Ask the question directly without context
                logger.info(f"Generating answer WITHOUT context for query ID {qid}...")
                response = llm.invoke(question) # Assuming the LLM can handle a direct string query
                answer = response.content
                logger.debug(f"Generated answer WITHOUT context for {qid}: {answer[:100]}...")

            qa_rag_result.append({"q": question, "q_id": qid, "a": answer, "ref": ref_docs_content})

        except Exception as e:
            logger.error(f"Error generating RAG answer for query ID {qid} (use_context={use_context}): {e}", exc_info=True)
            # Optionally add error info to results
            qa_rag_result.append({"q": question, "q_id": qid, "a": None, "ref": ref_docs_content, "error": str(e)})

    logger.info(f"Saving {len(qa_rag_result)} RAG results to {output_filename}...")
    json_object = json.dumps(qa_rag_result, indent=2)
    try:
        with open(output_filename, "w") as f:
            f.write(json_object)
        logger.info("RAG results saved successfully.")
    except IOError as e:
        logger.error(f"Error writing RAG results to file {output_filename}: {e}")


def run_judge(input_filename: str, output_filename: str):
    """
    Placeholder function for running Judgement benchmark using results from an input file.

    Args:
        input_filename: Path to the JSON file containing RAG results (from run_rag).
        output_filename: Path to the output file for Judgement results.
    """
    logger.info(f"Running Judgement benchmark using input: {input_filename}, output: {output_filename}")
    try:
        # Note: Ensure CORRECTNESS_PROMPT is defined/imported correctly
        correctness_evaluator = create_llm_as_judge(
                    prompt=CORRECTNESS_PROMPT,
                    feedback_key="correctness",
                    model=JUDGE_MODEL_NAME,
        )
    except NameError:
         logger.error("CORRECTNESS_PROMPT is not defined. Please import or define it.")
         return
    except Exception as e:
        logger.error(f"Failed to initialize LLM judge: {e}", exc_info=True)
        return

    judge_results = []
    input_data = []
    true_count = 0
    false_count = 0
    error_count = 0
    skipped_count = 0
    try:
        with open(input_filename, 'r') as f:
            input_data = json.load(f)
        logger.info(f"Loaded {len(input_data)} items from {input_filename} for judgement.")
    except FileNotFoundError:
        logger.error(f"Error: Input file not found at {input_filename}")
        return
    except json.JSONDecodeError:
        logger.error(f"Error: Could not decode JSON from {input_filename}")
        return
    except Exception as e:
        logger.error(f"An unexpected error occurred while reading the input file: {e}", exc_info=True)
        return

    for idx, item in enumerate(input_data):
        logger.info(f"Judging item {idx + 1}/{len(input_data)}...")
        # Validate required keys in the input item
        question = item.get("q")
        answer = item.get("a")
        reference = item.get("ref") # Assuming 'ref' contains the reference *answer* or context needed by the prompt

        if question is None or answer is None or reference is None:
            logger.warning(f"Skipping item {idx + 1} due to missing 'q', 'a', or 'ref' key.")
            judge_results.append({
                "input_data": item,
                "evaluation": {"error": "Missing required keys (q, a, or ref)"}
            })
            skipped_count += 1
            continue
        # Handle cases where RAG failed previously
        if item.get("error"):
             logger.warning(f"Skipping judgement for item {idx + 1} due to previous RAG error: {item['error']}")
             judge_results.append({
                "input_data": item,
                "evaluation": {"error": f"Skipped due to RAG error: {item['error']}"}
             })
             skipped_count += 1
             continue


        try:
            # Ensure the reference_outputs matches what CORRECTNESS_PROMPT expects
            # If 'ref' contains reference *documents*, the prompt might need adjustment
            # or the reference answer needs to be prepared differently.
            eval_result = correctness_evaluator(
                inputs=question,
                outputs=answer,
                reference_outputs=reference,
            )
            judge_results.append({
                "input_data": item,
                "evaluation": eval_result
            })
            logger.info(f"  Judgement result: {eval_result}")
            # Count scores
            if isinstance(eval_result, dict) and "score" in eval_result:
                if eval_result["score"] is True:
                    true_count += 1
                elif eval_result["score"] is False:
                    false_count += 1
                else:
                    logger.warning(f"Item {idx + 1}: Unexpected score value type: {type(eval_result['score'])}. Score: {eval_result['score']}")
            else:
                 logger.warning(f"Item {idx + 1}: Score key not found or invalid format in eval_result: {eval_result}")

        except Exception as e:
            logger.error(f"Error judging item {idx + 1}: {e}", exc_info=True)
            error_count += 1
            # Optionally skip or add error info to results
            judge_results.append({
                "input_data": item,
                "evaluation": {"error": str(e)}
            })

    # Log summary statistics
    total_processed = len(input_data)
    successful_judgements = true_count + false_count
    logger.info("--- Judgement Summary ---")
    logger.info(f"Total items read: {total_processed}")
    logger.info(f"Items skipped (missing keys/RAG error): {skipped_count}")
    logger.info(f"Items failed during judgement: {error_count}")
    logger.info(f"Items successfully judged: {successful_judgements}")
    logger.info(f"  Score TRUE: {true_count}")
    logger.info(f"  Score FALSE: {false_count}")
    logger.info("-------------------------")


    logger.info(f"Saving {len(judge_results)} judgement results to {output_filename}...")
    try:
        # Use a helper function for JSON writing if desired
        json_object = json.dumps(judge_results, indent=2)
        with open(output_filename, "w") as f:
            f.write(json_object)
        logger.info("Judgement results saved successfully.")
    except IOError as e:
        logger.error(f"Error writing judgement results to file {output_filename}: {e}")
    except Exception as e:
        logger.error(f"An unexpected error occurred while saving the judgement results: {e}", exc_info=True)


def main():
    parser = argparse.ArgumentParser(description="Run IR, RAG, or Judgement benchmarks.")
    supported_datasets = ["beir/nq", "beir/msmarco"]
    supported_cmds = ["ir", "rag", "judge"]

    parser.add_argument(
        "cmd",
        type=str,
        choices=supported_cmds,
        help=f"Command to run ({', '.join(supported_cmds)})",
    )
    parser.add_argument(
        "--dataset",
        type=str,
        default="beir/nq",
        choices=supported_datasets,
        help=f"Name of the ir_datasets dataset to use (supported: {', '.join(supported_datasets)}; default: beir/nq)",
    )
    parser.add_argument(
        "--output",
        type=str,
        default=DEFAULT_OUTPUT_FILENAME,
        help=f"Output JSON filename (default: {DEFAULT_OUTPUT_FILENAME})",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_QUERY_LIMIT,
        help=f"Maximum number of queries to process in 'ir' command (default: {DEFAULT_QUERY_LIMIT})",
    )
    parser.add_argument(
        "--top-k", # Added argument for top-k results in IR
        type=int,
        default=IR_RESULT_LIMIT,
        help=f"Number of top results to keep from 'ir' command (default: {IR_RESULT_LIMIT})",
    )
    parser.add_argument(
        "--input",
        type=str,
        help="Input JSON filename (required for 'rag' and 'judge' commands)",
    )
    parser.add_argument(
        "--no-context",
        action="store_false", # Sets use_context to False when flag is present
        dest="use_context",
        help="Disable sending retrieved context to the LLM in the 'rag' command (default: context is used)",
    )
    args = parser.parse_args()

    # Set default for use_context if not provided (action='store_false' doesn't set default automatically)
    if not hasattr(args, 'use_context'):
        args.use_context = True # Default behavior is to use context

    logger.info(f"Executing command: {args.cmd}")
    logger.info(f"Arguments: {args}")

    if args.cmd == "ir":
        run_ir(args.dataset, args.output, args.limit, args.top_k) # Pass top_k
    elif args.cmd == "rag":
        if not args.input:
            parser.error("--input is required when cmd is 'rag'")
        run_rag(args.dataset, args.input, args.output, args.use_context) # Pass use_context
    elif args.cmd == "judge":
        if not args.input:
            # Also update the help text for --input to reflect its use by 'judge'
            parser.error("--input is required when cmd is 'judge'")
        run_judge(args.input, args.output)
    else:
        # This case should not happen due to argparse choices, but added for safety
        logger.error(f"Error: Unknown command '{args.cmd}'")


if __name__ == "__main__":
    # Consider adding more robust argument parsing or configuration loading here if needed
    main()

