import logging
import os
import time
import threading
import queue
import requests
import socks
import socket
from contextlib import contextmanager

# Context manager for applying SOCKS5 proxy if enabled
@contextmanager
def socks5_proxy_context(use_socks5):
    """
    Context manager to apply SOCKS5 proxy settings for network operations.
    If use_socks5 is True, it temporarily patches the socket to use the proxy.
    """
    if use_socks5:
        original_socket = socket.socket
        socks.set_default_proxy(socks.SOCKS5, "127.0.0.1", 1055)  # Adjust proxy settings as needed
        socket.socket = lambda *args, **kwargs: socks.socksocket(*args, **kwargs)
        try:
            yield
        finally:
            socket.socket = original_socket
    else:
        yield

class PDFManager:
    """
    PDFManager downloads PDFs from arXiv or S3 concurrently, using queues to manage
    downloads and processing.
    """
    def __init__(self, s3_client, bucket, cache_dir, url_throttle_seconds, use_socks5, max_download_threads=3):
        """
        Initialize the PDFManager with S3 client, bucket, cache directory, URL throttle,
        SOCKS5 setting, and thread count.
        """
        self.s3_client = s3_client
        self.bucket = bucket
        self.cache_dir = cache_dir
        self.url_throttle_seconds = url_throttle_seconds
        self.use_socks5 = use_socks5
        self.max_download_threads = max_download_threads
        self.download_queue = queue.Queue()  # Queue for records to download
        self.processing_queue = queue.Queue()  # Queue for downloaded PDFs
        self.stop_event = threading.Event()
        self.last_url_download_time = 0
        self.url_download_lock = threading.Lock()
        self.download_threads = [threading.Thread(target=self.download_worker) for _ in range(max_download_threads)]
        self.processing_thread = threading.Thread(target=self.processing_worker)

    def start(self, record_generator, process_callback):
        """
        Start downloading and processing PDFs using the provided record generator and callback.
        """
        self.process_callback = process_callback

        # Enqueue records as dictionaries with necessary attributes
        for record in record_generator:
            record_data = {
                'paper_id': record.paper_id,
                'hash': record.hash
            }
            self.download_queue.put((record, record_data))

        # Start processing thread
        self.processing_thread.start()

        # Start download threads
        for thread in self.download_threads:
            thread.start()

        # Wait for downloads to complete
        self.download_queue.join()
        self.stop_event.set()

        # Wait for download threads to finish
        for thread in self.download_threads:
            thread.join()

        # Signal processing thread to stop
        self.processing_queue.put(None)
        self.processing_thread.join()

    def download_worker(self):
        """
        Worker thread that pulls records from download_queue and downloads PDFs.
        """
        while not self.stop_event.is_set():
            try:
                record, record_data = self.download_queue.get(timeout=1)
                try:
                    pdf_path = self.download_pdf(record_data)
                    if pdf_path:
                        self.processing_queue.put((record, pdf_path))
                except Exception as e:
                    logging.error(f"Error downloading {record_data['paper_id']}: {e}")
                finally:
                    self.download_queue.task_done()
            except queue.Empty:
                continue

    def processing_worker(self):
        """
        Worker thread that processes downloaded PDFs from processing_queue.
        """
        while True:
            item = self.processing_queue.get()
            if item is None:
                break
            record, pdf_path = item
            try:
                self.process_callback(record, pdf_path)
            except Exception as e:
                logging.error(f"Error processing {record.paper_id}: {e}")
            self.processing_queue.task_done()

    def download_pdf(self, record_data):
        """
        Download a PDF from cache, S3, or URL with retries and validation.
        """
        cache_path = os.path.join(self.cache_dir, f"{record_data['hash']}.pdf")
        if os.path.exists(cache_path) and self.validate_pdf(cache_path):
            return cache_path

        if self.s3_client:
            s3_path = self.download_from_s3(record_data, cache_path)
            if s3_path and self.validate_pdf(s3_path):
                return s3_path

        for attempt in range(1, 4):
            try:
                self.download_from_url(record_data, cache_path)
                if self.validate_pdf(cache_path):
                    return cache_path
                else:
                    os.remove(cache_path)
                    if attempt < 3:
                        time.sleep(10 * attempt)
                    else:
                        raise Exception("Max retries reached")
            except Exception as e:
                if os.path.exists(cache_path):
                    os.remove(cache_path)
                raise e
        return None

    def download_from_s3(self, record_data, target_path):
        """
        Download a PDF from S3, applying SOCKS5 proxy if enabled.
        """
        key = f"arxiv/{record_data['hash']}.pdf"
        try:
            with socks5_proxy_context(self.use_socks5):
                self.s3_client.download_file(self.bucket, key, target_path)
            return target_path
        except Exception:
            return None

    def download_from_url(self, record_data, target_path):
        """
        Download a PDF from an arXiv URL with throttling.
        """
        with self.url_download_lock:
            time_since_last = time.time() - self.last_url_download_time
            if time_since_last < self.url_throttle_seconds:
                time.sleep(self.url_throttle_seconds - time_since_last)
            pdf_url = f"https://arxiv.org/pdf/{record_data['paper_id']}.pdf"
            response = requests.get(pdf_url, timeout=60)
            if response.status_code == 200:
                with open(target_path, 'wb') as f:
                    f.write(response.content)
                self.last_url_download_time = time.time()
                return target_path
            else:
                raise Exception(f"Failed to download: status code {response.status_code}")

    def validate_pdf(self, path):
        """
        Validate a PDF by checking its magic number.
        """
        try:
            with open(path, 'rb') as f:
                return f.read(4) == b'%PDF'
        except:
            return False
