import logging
import os
import glob
import requests
import torch
import platform
import cpuinfo
import socket
import socks
import contextlib
from sqlalchemy import inspect, text # Needed for check_database_tables
from PIL import Image # Needed for _save_chunk_embeddings image size calculation

# Helper functions originally from arxivapp.py

def download_pdf(url, output_path):
    """Download a PDF from a URL and save it to the specified path.

    Args:
        url: URL to download the PDF from
        output_path: Path to save the PDF to

    Returns:
        True if the download was successful, False otherwise
    """
    logging.info(f"Downloading PDF from {url}...")
    try:
        # Note: This helper doesn't handle proxies; proxy logic is in ArxivManager.download_from_url
        response = requests.get(url, timeout=60)
        if response.status_code == 200:
            # Check if the content is actually a PDF
            if response.headers.get('Content-Type', '').lower() in ['application/pdf', 'binary/octet-stream'] or response.content[:4] == b'%PDF':
                with open(output_path, "wb") as f:
                    f.write(response.content)
                logging.info(f"Successfully downloaded PDF to {output_path}")
                return True
            else:
                logging.error(f"Error: Downloaded content is not a PDF (Content-Type: {response.headers.get('Content-Type')})")
                # Consider removing the invalid file
                if os.path.exists(output_path):
                    os.remove(output_path)
                return False
        else:
            logging.error(f"Failed to download PDF: status code {response.status_code}")
            return False
    except Exception as e:
        logging.error(f"Error downloading PDF: {e}")
        return False

def clean_directory(directory, file_types=None):
    """Clean a directory by removing files of specified types."""
    if not os.path.exists(directory):
        return 0

    if file_types is None:
        file_types = ['.jpg', '.jpeg', '.png', '.gif']

    count = 0
    for file_type in file_types:
        for file_path in glob.glob(os.path.join(directory, f"*{file_type}")):
            try:
                os.remove(file_path)
                count += 1
            except Exception as e:
                logging.error(f"Could not remove {file_path}: {e}")

    return count

def get_gpu_memory_info():
    """Get the current GPU memory usage information."""
    if not torch.cuda.is_available():
        return "GPU not available"

    try:
        current_device = torch.cuda.current_device()
        total_memory = torch.cuda.get_device_properties(current_device).total_memory / (1024**3)  # in GB
        free_memory, total_mem_driver = torch.cuda.mem_get_info() # free and total reported by driver
        free_memory /= (1024**3) # in GB
        used_memory = total_memory - free_memory # Use total_memory from properties

        return {
            "device": torch.cuda.get_device_name(current_device),
            "total_memory_gb": round(total_memory, 2),
            "used_memory_gb": round(used_memory, 2),
            "free_memory_gb": round(free_memory, 2),
            "memory_allocated_gb": round(torch.cuda.memory_allocated() / (1024**3), 2),
            "max_memory_allocated_gb": round(torch.cuda.max_memory_allocated() / (1024**3), 2)
        }
    except Exception as e:
        logging.error(f"Error getting GPU memory info: {e}")
        return f"Error getting GPU info: {e}"


def get_node_info():
    """Gather information about the current processing node."""
    info = {}
    try:
        info['hostname'] = platform.node()
        info['os_info'] = f"{platform.system()} {platform.release()} ({platform.machine()})"
        info['python_version'] = platform.python_version()

        try:
            cpu_data = cpuinfo.get_cpu_info()
            info['cpu_info'] = cpu_data.get('brand_raw', 'Unknown CPU')
        except Exception as cpu_e:
            logging.warning(f"Warning: Could not get detailed CPU info: {cpu_e}")
            info['cpu_info'] = platform.processor() # Fallback

        # Get GPU info if available
        if torch.cuda.is_available():
            try:
                info['gpu_model'] = torch.cuda.get_device_name(torch.cuda.current_device())
            except Exception as gpu_e:
                logging.warning(f"Warning: Could not get GPU info: {gpu_e}")
                info['gpu_model'] = "Unknown GPU"
        else:
            info['gpu_model'] = "No GPU"

        # Use hostname as the primary identifier
        info['node_identifier'] = info['hostname']

    except Exception as e:
        logging.error(f"Error gathering node info: {e}")
        # Provide defaults if gathering fails
        info.setdefault('hostname', 'unknown_host')
        info.setdefault('node_identifier', 'unknown_host')
        info.setdefault('os_info', 'unknown_os')
        info.setdefault('python_version', 'unknown_python')
        info.setdefault('cpu_info', 'unknown_cpu')
        info.setdefault('gpu_model', 'unknown_gpu_status')

    return info


@contextlib.contextmanager
def socks5_proxy_context(use_proxy: bool):
    """Context manager to temporarily enable SOCKS5 proxy for socket operations."""
    if not use_proxy:
        yield # Do nothing if proxy is not requested
        return

    original_socket = socket.socket
    original_default_proxy = socks.get_default_proxy() # Store original default proxy settings
    try:
        # Define the proxied socket function specifically for this context
        def proxied_socket(*args, **kwargs):
            s = socks.socksocket(*args, **kwargs)
            # Explicitly set proxy for this socket instance
            s.set_proxy(socks.SOCKS5, "127.0.0.1", 1055)
            return s

        # Set default proxy for libraries that might use it implicitly (like older boto versions)
        socks.set_default_proxy(socks.SOCKS5, "127.0.0.1", 1055)
        # Monkey-patch the socket module
        socket.socket = proxied_socket
        logging.info("SOCKS5 proxy enabled for socket operations within this context.")
        yield
    finally:
        # Restore the original socket and default proxy settings
        socket.socket = original_socket
        if original_default_proxy:
            socks.set_default_proxy(original_default_proxy[0], original_default_proxy[1], original_default_proxy[2])
        else:
            socks.set_default_proxy(None) # Clear the default proxy if none was set before
        logging.info("SOCKS5 proxy disabled, original socket and default proxy restored.")

def check_database_tables(engine):
    """Check database connection and print table existence status."""
    try:
        # Get database information
        conn_info = engine.url
        logging.info(f"Connected to database: {conn_info.database}")
        logging.info(f"Username: {conn_info.username}")
        logging.info(f"Host: {conn_info.host}")
        logging.info(f"Port: {conn_info.port}")

        # Check if tables exist
        inspector = inspect(engine)
        table_names = inspector.get_table_names()

        logging.info("Table status:") # Removed newline for cleaner log
        # Check for specific tables used by the application
        required_tables = ['ts_arxiv', 'ts_processing_node', 'ts_arxiv_embed_text', 'ts_arxiv_embed_image']
        for table_name in required_tables:
            exists = table_name in table_names
            logging.info(f"  - {table_name}: {'EXISTS' if exists else 'MISSING'}")

            # If table exists, print column information (optional detail)
            # if exists:
            #     try:
            #         columns = inspector.get_columns(table_name)
            #         logging.debug(f"    Columns: {', '.join(col['name'] for col in columns)}") # Changed to logging.debug
            #     except Exception as inspect_e:
            #         logging.warning(f"    Could not inspect columns: {inspect_e}") # Changed to logging.warning

        # # Test a simple query on each existing required table to verify permissions
        # logging.info("\nTesting queries:") # Kept newline for section break if uncommented
        # for table_name in required_tables:
        #     if table_name in table_names:
        #         try:
        #             with engine.connect() as connection:
        #                 # Use text() for literal SQL
        #                 query = text(f"SELECT COUNT(*) FROM {table_name}")
        #                 result = connection.execute(query)
        #                 count = result.scalar_one_or_none() # Use scalar_one_or_none for safety
        #                 logging.info(f"  - {table_name}: {count if count is not None else 'N/A'} rows (Query OK)")
        #         except Exception as e:
        #             logging.error(f"  - {table_name}: Query ERROR - {type(e).__name__}: {e}")
        #     elif table_name in required_tables: # Only report error for required tables that are missing
        #          logging.error(f"  - {table_name}: Query ERROR - Table missing")


        return table_names
    except Exception as e:
        logging.error(f"Error connecting to or inspecting database: {e}")
        return []
