import boto3
import threading
import queue
import logging
import time
import uuid
import os
import tarfile
import sys
import concurrent.futures
import random
from typing import Callable, Dict, Any, Optional, List, Union
import requests
from datetime import datetime, timedelta
from botocore.config import Config

class TimeoutError(Exception):
    """Exception raised when an operation times out."""
    pass

class BackgroundS3Uploader:
    """
    A class to handle S3 uploads in the background using worker threads.
    
    This class manages a queue of upload tasks and processes them in background threads
    while the main application continues to run. It provides callback hooks for
    preparation and cleanup operations.
    
    Designed to work with custom S3-compatible storage services by using the 
    endpoint_url parameter instead of region_name.
    
    Supports SOCKS5 proxy via S3_USE_SOCKS5 environment variable.
    
    Monitors S3 health and can pause processing and exit on sustained failures.
    
    Implements timeout for individual uploads.
    """
    
    def __init__(self, 
                 endpoint_url: Optional[str] = None,
                 bucket: Optional[str] = None,
                 aws_access_key_id: Optional[str] = None,
                 aws_secret_access_key: Optional[str] = None,
                 num_workers: int = 3,
                 max_queue_size: int = 100,
                 failure_threshold: int = 3,
                 failure_timeout_minutes: int = 5,
                 upload_timeout_seconds: int = 60):
        """
        Initialize the background uploader.
        
        Args:
            endpoint_url: S3 endpoint URL. If None, uses the S3_ENDPOINT env var.
            bucket: Default S3 bucket name. If None, uses the S3_BUCKET env var.
            aws_access_key_id: AWS access key ID. If None, uses AWS_ACCESS_KEY_ID env var.
            aws_secret_access_key: AWS secret access key. If None, uses AWS_SECRET_ACCESS_KEY env var.
            num_workers: Number of worker threads to process uploads.
            max_queue_size: Maximum size of the task queue.
            failure_threshold: Number of consecutive failures before considering S3 inaccessible.
            failure_timeout_minutes: Minutes to wait before exiting after persistent failure.
            upload_timeout_seconds: Timeout for individual S3 upload operations in seconds.
        """
        self.num_workers = num_workers
        self.failure_threshold = failure_threshold
        self.failure_timeout_minutes = failure_timeout_minutes
        self.upload_timeout_seconds = upload_timeout_seconds
        
        # Get configuration from environment variables if not provided
        self.endpoint_url = endpoint_url or os.environ.get('S3_ENDPOINT')
        self.default_bucket = bucket or os.environ.get('S3_BUCKET')
        access_key = aws_access_key_id or os.environ.get('AWS_ACCESS_KEY_ID')
        secret_key = aws_secret_access_key or os.environ.get('AWS_SECRET_ACCESS_KEY')
        
        if not self.endpoint_url:
            raise ValueError("S3 endpoint URL must be provided either as a parameter or via S3_ENDPOINT env var")

        # -------------------------------------------------------------------
        #  (1) decide whether we need a SOCKS proxy
        # -------------------------------------------------------------------
        proxy_url: str | None = None
        if os.getenv("S3_USE_SOCKS5"):           # just existence is enough
            proxy_url = os.getenv("S3_SOCKS5_PROXY",
                                "socks5h://127.0.0.1:1055")
            logging.info(f"S3 traffic will use SOCKS5 tunnel  ➜  {proxy_url}")

        self.use_socks5   = proxy_url is not None
        self.socks5_proxy = proxy_url
        
        # -------------------------------------------------------------------
        #  (2) build ONE and only one botocore Config
        #      – all time-outs / retries go here
        # -------------------------------------------------------------------
        client_cfg = Config(
            connect_timeout   = self.upload_timeout_seconds,
            read_timeout      = self.upload_timeout_seconds,
            retries           = {"max_attempts": 3, "mode": "standard"},
            signature_version = "s3v4",
            s3                = {"addressing_style": "path"},
        )

        # -------------------------------------------------------------------
        #  (3) create an ordinary boto3 Session
        #      and a low-level botocore client (same for both paths)
        # -------------------------------------------------------------------
        boto_session = boto3.session.Session()
        self.s3 = boto_session.client(
            "s3",
            endpoint_url          = self.endpoint_url,
            aws_access_key_id     = access_key,
            aws_secret_access_key = secret_key,
            config                = client_cfg,
        )

        # -------------------------------------------------------------------
        #  (4) *if* a SOCKS proxy is requested, patch the HTTP layer
        # -------------------------------------------------------------------
        if proxy_url:
            #
            # boto3 ⇢ botocore ⇢ urllib3   →   we can replace the PoolManager
            #
            from urllib3.contrib.socks import SOCKSProxyManager
            from botocore.httpsession   import URLLib3Session

            # reusable pool that knows how to dial SOCKS5
            _socks_pool = SOCKSProxyManager(
                proxy_url,
                timeout=self.upload_timeout_seconds,
                maxsize=5,  # Allow up to 5 connections for in-house S3
                block=True   # Block when pool is full rather than discarding connections
            )

            # point the client's HTTP session at the new pool
            self.s3._endpoint.http_session._manager = _socks_pool
            logging.info("Patched botocore's http_session with SOCKSProxyManager (maxsize=5, block=True)")

        # Create a queue for tasks
        self.task_queue = queue.Queue(maxsize=max_queue_size)
        
        # Create worker threads
        self.workers = []
        self.running = True
        
        # Statistics
        self.stats_lock = threading.Lock()
        self.total_queued = 0
        self.total_completed = 0
        self.total_failed = 0
        self.total_timeouts = 0
        self.in_progress = {}  # task_id -> start_time
        
        # Health monitoring
        self.health_lock = threading.Lock()
        self.consecutive_failures = 0
        self.last_success_time = datetime.now()
        self.first_failure_time = None
        self.s3_healthy = True
        self.exit_requested = False
        
        # Thread executor for upload timeouts
        self.thread_pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=num_workers, 
            thread_name_prefix="s3upload_"
        )
        
        # Start health monitoring thread
        self.health_thread = threading.Thread(target=self._health_monitor_thread, daemon=True)
        self.health_thread.start()
        
        # Start worker threads
        for i in range(num_workers):
            worker = threading.Thread(target=self._worker_thread, daemon=True)
            worker.start()
            self.workers.append(worker)
        
        proxy_info = f" (using SOCKS5 proxy at {self.socks5_proxy})" if self.use_socks5 else ""
        logging.info(f"BackgroundS3Uploader initialized with endpoint {self.endpoint_url}{proxy_info}")
        logging.info(f"Upload timeout set to {self.upload_timeout_seconds} seconds")
    
    def _health_monitor_thread(self):
        """
        Thread that monitors S3 health and triggers exit if necessary.
        Checks every 60 seconds.
        """
        while self.running:
            try:
                # Check if we've been in an unhealthy state for too long
                with self.health_lock:
                    if not self.s3_healthy and self.first_failure_time is not None:
                        elapsed_time = datetime.now() - self.first_failure_time
                        timeout_seconds = self.failure_timeout_minutes * 60
                        
                        if elapsed_time.total_seconds() >= timeout_seconds:
                            logging.critical(
                                f"S3 has been inaccessible for {self.failure_timeout_minutes} minutes. "
                                f"Exiting process as configured."
                            )
                            self.exit_requested = True
                            # Give a moment for logs to flush
                            time.sleep(1)
                            sys.exit(1)
                
                # Perform a health check only if needed (when in a failure state)
                if self.consecutive_failures >= self.failure_threshold:
                    self._check_s3_health()
                
                # Wait before next check - 60 seconds instead of 30
                time.sleep(60)
                
            except Exception as e:
                logging.exception(f"Error in health monitor thread: {str(e)}")
                time.sleep(60)  # Wait after an exception
    
    def _check_s3_health(self):
        """
        Check if S3 is accessible by making a lightweight API call.
        """
        try:
            # Try to list buckets or perform a HEAD request on the bucket with timeout
            future = self.thread_pool.submit(self._do_health_check)
            result = future.result(timeout=self.upload_timeout_seconds)
            
            # If we get here, S3 is accessible
            with self.health_lock:
                was_unhealthy = not self.s3_healthy
                self.s3_healthy = True
                self.consecutive_failures = 0
                self.last_success_time = datetime.now()
                self.first_failure_time = None
            
            if was_unhealthy:
                logging.info("S3 connection restored. Resuming normal operation.")
            
            return True
            
        except (TimeoutError, concurrent.futures.TimeoutError) as e:
            logging.warning(f"S3 health check timed out after {self.upload_timeout_seconds} seconds")
            with self.health_lock:
                if self.s3_healthy:
                    self.first_failure_time = datetime.now()
                    logging.warning(f"S3 appears to be inaccessible: timeout")
                    logging.warning(f"Process will exit after {self.failure_timeout_minutes} minutes if not resolved.")
                
                self.s3_healthy = False
            
            return False
            
        except Exception as e:
            # S3 is not accessible
            with self.health_lock:
                if self.s3_healthy:
                    self.first_failure_time = datetime.now()
                    logging.warning(f"S3 appears to be inaccessible: {str(e)}")
                    logging.warning(f"Process will exit after {self.failure_timeout_minutes} minutes if not resolved.")
                
                self.s3_healthy = False
            
            return False
    
    def _do_health_check(self):
        """Perform the actual health check operation."""
        if self.default_bucket:
            self.s3.head_bucket(Bucket=self.default_bucket)
        else:
            self.s3.list_buckets()
        return True
    
    def _record_upload_success(self):
        """Record a successful upload to track S3 health."""
        with self.health_lock:
            was_unhealthy = not self.s3_healthy
            self.consecutive_failures = 0
            self.s3_healthy = True
            self.last_success_time = datetime.now()
            self.first_failure_time = None
            
            if was_unhealthy:
                logging.info("S3 connection restored. Resuming normal operation.")
    
    def _record_upload_failure(self, is_timeout=False):
        """Record a failed upload to track S3 health."""
        with self.health_lock:
            self.consecutive_failures += 1
            
            if self.consecutive_failures >= self.failure_threshold:
                if self.s3_healthy:
                    self.first_failure_time = datetime.now()
                    self.s3_healthy = False
                    failure_type = "timeout" if is_timeout else "error"
                    logging.warning(
                        f"S3 appears to be inaccessible after {self.consecutive_failures} "
                        f"consecutive upload failures ({failure_type})."
                    )
                    logging.warning(
                        f"Process will exit after {self.failure_timeout_minutes} minutes "
                        f"if not resolved."
                    )
    
    def _worker_thread(self):
        """Worker thread that processes upload tasks from the queue."""
        while self.running:
            try:
                # Get a task from the queue with a timeout
                task = self.task_queue.get(timeout=1.0)
                
                task_id = task['id']
                
                with self.stats_lock:
                    self.in_progress[task_id] = time.time()
                
                try:
                    # Run the preparation callback if provided
                    if task.get('prepare_callback'):
                        prepare_result = task['prepare_callback'](task)
                        if prepare_result is not None:
                            task.update(prepare_result)
                    
                    # Perform the upload with timeout
                    try:
                        future = self.thread_pool.submit(self._perform_upload, task)
                        future.result(timeout=self.upload_timeout_seconds)
                        
                        # Run the cleanup callback if provided
                        if task.get('cleanup_callback'):
                            task['cleanup_callback'](task, success=True)
                        
                        with self.stats_lock:
                            self.total_completed += 1
                            if task_id in self.in_progress:
                                del self.in_progress[task_id]
                        
                        # Record successful upload for health monitoring
                        self._record_upload_success()
                        
                        logging.info(f"Successfully completed upload task {task_id} to {task['bucket']}/{task['key']}")
                        
                    except concurrent.futures.TimeoutError:
                        # The upload timed out
                        logging.error(f"Upload task {task_id} timed out after {self.upload_timeout_seconds} seconds")
                        
                        # Cancel the future if possible
                        future.cancel()
                        
                        # Record timeout for health monitoring
                        self._record_upload_failure(is_timeout=True)
                        
                        # Run the cleanup callback with success=False if provided
                        if task.get('cleanup_callback'):
                            try:
                                task['cleanup_callback'](task, success=False)
                            except Exception as cleanup_error:
                                logging.exception(f"Error in cleanup callback for task {task_id}: {str(cleanup_error)}")
                        
                        with self.stats_lock:
                            self.total_failed += 1
                            self.total_timeouts += 1
                            if task_id in self.in_progress:
                                del self.in_progress[task_id]
                    
                except Exception as e:
                    logging.exception(f"Error processing upload task {task_id}: {str(e)}")
                    
                    # Record failed upload for health monitoring
                    self._record_upload_failure()
                    
                    # Run the cleanup callback with success=False if provided
                    if task.get('cleanup_callback'):
                        try:
                            task['cleanup_callback'](task, success=False)
                        except Exception as cleanup_error:
                            logging.exception(f"Error in cleanup callback for task {task_id}: {str(cleanup_error)}")
                    
                    with self.stats_lock:
                        self.total_failed += 1
                        if task_id in self.in_progress:
                            del self.in_progress[task_id]
                
                finally:
                    # Mark the task as done in the queue
                    self.task_queue.task_done()
                
            except queue.Empty:
                # Queue is empty, just continue and try again
                continue
            except Exception as e:
                logging.exception(f"Unexpected error in worker thread: {str(e)}")
                
    def _perform_upload(self, task: Dict[str, Any]):
        """
        Perform the actual S3 upload operation.
        
        Args:
            task: The upload task containing necessary information.
        """
        bucket = task['bucket']
        key = task['key']
        
        # Handle different types of file sources
        if 'file_path' in task:
            # Upload from a local file
            self.s3.upload_file(
                Filename=task['file_path'],
                Bucket=bucket,
                Key=key,
                ExtraArgs=task.get('extra_args', {}),
                Callback=task.get('progress_callback')
            )
        elif 'file_obj' in task:
            # Upload from a file-like object
            self.s3.upload_fileobj(
                Fileobj=task['file_obj'],
                Bucket=bucket,
                Key=key,
                ExtraArgs=task.get('extra_args', {}),
                Callback=task.get('progress_callback')
            )
        elif 'data' in task:
            # Upload from raw data
            self.s3.put_object(
                Body=task['data'],
                Bucket=bucket,
                Key=key,
                **task.get('extra_args', {})
            )
        else:
            raise ValueError("Task must contain one of 'file_path', 'file_obj', or 'data'")
    
    def queue_upload(self, 
                    bucket: Optional[str] = None, 
                    key: str = None,
                    file_path: Optional[str] = None,
                    directory_path: Optional[str] = None,
                    file_obj: Optional[Any] = None,
                    data: Optional[bytes] = None,
                    prepare_callback: Optional[Callable] = None,
                    cleanup_callback: Optional[Callable] = None,
                    progress_callback: Optional[Callable] = None,
                    extra_args: Optional[Dict[str, Any]] = None,
                    task_id: Optional[str] = None,
                    **kwargs) -> str:
        """
        Queue a file or directory for upload to S3.
        
        Args:
            bucket: S3 bucket name. If None, uses the default bucket.
            key: S3 object key.
            file_path: Path to a local file to upload.
            directory_path: Path to a local directory to upload (will be tarred).
            file_obj: File-like object to upload.
            data: Raw data to upload.
            prepare_callback: Function to call before uploading to prepare the file.
                              Should accept the task dict and can return a dict to update the task.
            cleanup_callback: Function to call after uploading to clean up.
                             Should accept the task dict and a success flag.
            progress_callback: Function to call to report upload progress.
            extra_args: Extra arguments to pass to S3 upload.
            task_id: Optional task ID. If not provided, a UUID will be generated.
            **kwargs: Additional task parameters.
            
        Returns:
            Task ID for the queued upload.
        """
        source_count = sum(x is not None for x in [file_path, directory_path, file_obj, data])
        if source_count != 1:
            raise ValueError("Exactly one of file_path, directory_path, file_obj, or data must be provided")
        
        if key is None:
            raise ValueError("S3 object key must be provided")
            
        # Use default bucket if not specified
        if bucket is None:
            if self.default_bucket is None:
                raise ValueError("S3 bucket name must be provided either as a parameter or via S3_BUCKET env var")
            bucket = self.default_bucket
        
        if task_id is None:
            task_id = str(uuid.uuid4())
        
        task = {
            'id': task_id,
            'bucket': bucket,
            'key': key,
            'prepare_callback': prepare_callback,
            'cleanup_callback': cleanup_callback,
            'progress_callback': progress_callback,
            'extra_args': extra_args or {},
            **kwargs
        }
        
        if file_path is not None:
            task['file_path'] = file_path
        elif directory_path is not None:
            task['directory_path'] = directory_path
            # If directory_path is provided but no prepare_callback, use the default tar preparation
            if prepare_callback is None:
                task['prepare_callback'] = self.default_directory_prepare
            # If directory_path is provided but no cleanup_callback, use the default tar cleanup
            if cleanup_callback is None:
                task['cleanup_callback'] = self.default_tar_cleanup
        elif file_obj is not None:
            task['file_obj'] = file_obj
        elif data is not None:
            task['data'] = data
        
        self.task_queue.put(task)
        
        with self.stats_lock:
            self.total_queued += 1
        
        logging.info(f"Queued upload task {task_id} for {bucket}/{key}")
        return task_id
    
    @staticmethod
    def default_directory_prepare(task):
        """
        Default preparation callback for directory uploads.
        Creates a tar archive (without compression) of the directory.
        
        Args:
            task: The upload task containing the directory_path.
            
        Returns:
            Updated task dict with file_path pointing to the tar archive.
        
        Raises:
            FileExistsError: If the tar file already exists, indicating a potential collision.
        """
        directory_path = task['directory_path']
        if not os.path.isdir(directory_path):
            raise ValueError(f"Directory does not exist: {directory_path}")
        
        # Create a temporary tar file
        dir_name = os.path.basename(os.path.normpath(directory_path))
        tar_file_path = f"{directory_path}.tar"
        
        # Check if the tar file already exists (unexpected collision)
        if os.path.exists(tar_file_path):
            # Log the collision as an unexpected event and fail this upload
            error_msg = (
                f"Tar file collision detected: {tar_file_path} already exists. "
                f"This could indicate a duplicate directory name or that another process "
                f"is already handling this directory. This upload attempt will be skipped."
            )
            logging.error(error_msg)
            raise FileExistsError(error_msg)
        
        logging.info(f"Creating tar archive of directory {directory_path} at {tar_file_path}")
        
        try:
            # Create tar archive without compression
            with tarfile.open(tar_file_path, "w") as tar:
                # Add all files from the directory to the archive
                # Use arcname to make the tar have a top-level directory matching the source dir name
                tar.add(directory_path, arcname=dir_name)
        except Exception as e:
            # If we encountered an error during tar creation, try to clean up
            if os.path.exists(tar_file_path):
                try:
                    os.remove(tar_file_path)
                    logging.info(f"Cleaned up incomplete tar file after error: {tar_file_path}")
                except Exception as cleanup_e:
                    logging.warning(f"Failed to clean up incomplete tar file: {tar_file_path}: {str(cleanup_e)}")
            
            logging.error(f"Failed to create tar archive for {directory_path}: {str(e)}")
            raise
        
        # Update the task to use the tar file instead of the directory
        return {
            'file_path': tar_file_path,
            'original_directory_path': directory_path,
            'extra_args': {**task.get('extra_args', {}), 'ContentType': 'application/x-tar'}
        }
    
    @staticmethod
    def default_tar_cleanup(task, success):
        """
        Default cleanup callback for tar archives.
        Removes the temporary tar file.
        
        Args:
            task: The upload task containing the file_path to the tar file.
            success: Whether the upload was successful.
        """
        if 'file_path' in task and task.get('original_directory_path'):
            try:
                os.remove(task['file_path'])
                logging.info(f"Removed temporary tar file: {task['file_path']}")
            except Exception as e:
                logging.error(f"Error removing temporary tar file: {e}")
    
    def wait_for_completion(self, timeout: Optional[float] = None) -> bool:
        """
        Wait for all queued tasks to complete.
        
        Args:
            timeout: Maximum time to wait in seconds. None means wait indefinitely.
            
        Returns:
            True if all tasks completed, False if timeout occurred.
        """
        try:
            self.task_queue.join()
            return True
        except (KeyboardInterrupt, Exception):
            return False
    
    def get_status(self) -> Dict[str, Any]:
        """
        Get the current status of the uploader.
        
        Returns:
            Dictionary with status information.
        """
        with self.stats_lock:
            with self.health_lock:
                status = {
                    'queued': self.task_queue.qsize(),
                    'in_progress': len(self.in_progress),
                    'in_progress_tasks': list(self.in_progress.keys()),
                    'completed': self.total_completed,
                    'failed': self.total_failed,
                    'timeouts': self.total_timeouts,
                    'total': self.total_queued,
                    'workers': self.num_workers,
                    'running': self.running,
                    'endpoint': self.endpoint_url,
                    'default_bucket': self.default_bucket,
                    'using_socks5': self.use_socks5,
                    'socks5_proxy': self.socks5_proxy if self.use_socks5 else None,
                    's3_healthy': self.s3_healthy,
                    'consecutive_failures': self.consecutive_failures,
                    'upload_timeout_seconds': self.upload_timeout_seconds,
                }
                
                # Add failure time information if in a failing state
                if not self.s3_healthy and self.first_failure_time:
                    elapsed = datetime.now() - self.first_failure_time
                    timeout = self.failure_timeout_minutes * 60
                    status.update({
                        'failure_start_time': self.first_failure_time.isoformat(),
                        'failure_duration_seconds': elapsed.total_seconds(),
                        'failure_timeout_seconds': timeout,
                        'seconds_until_exit': max(0, timeout - elapsed.total_seconds())
                    })
                
                return status
    
    def is_s3_healthy(self) -> bool:
        """
        Check if S3 is currently considered healthy.
        
        Returns:
            True if S3 is healthy, False otherwise.
        """
        with self.health_lock:
            return self.s3_healthy
    
    def should_pause_processing(self) -> bool:
        """
        Check if the main processing loop should pause due to S3 issues.
        
        Returns:
            True if processing should pause, False otherwise.
        """
        if self.exit_requested:
            return True
            
        return not self.is_s3_healthy()
    
    def shutdown(self, wait: bool = True):
        """
        Shutdown the uploader and its worker threads.
        
        Args:
            wait: If True, wait for all queued tasks to complete before shutting down.
        """
        if wait:
            self.wait_for_completion()
        
        self.running = False
        
        # Wait for all worker threads to finish
        for worker in self.workers:
            if worker.is_alive():
                worker.join(timeout=5.0)
        
        # Shutdown the thread pool
        self.thread_pool.shutdown(wait=False)
        
        logging.info("BackgroundS3Uploader has been shut down")
    
    def is_queue_full(self) -> bool:
        """Check if the upload queue is full."""
        return self.task_queue.full()
    
    def is_queue_empty(self) -> bool:
        """Check if the upload queue is empty."""
        return self.task_queue.empty()
    
    def get_queue_size(self) -> int:
        """Get the current number of items in the upload queue."""
        return self.task_queue.qsize()
    
    def cancel_all(self):
        """
        Cancel all pending tasks in the queue.
        Note: This will not stop tasks that are already being processed.
        """
        while not self.task_queue.empty():
            try:
                task = self.task_queue.get_nowait()
                self.task_queue.task_done()
            except queue.Empty:
                break
        
        logging.info("Cancelled all pending upload tasks")
    
    def __enter__(self):
        return self
    
    def __exit__(self, exc_type, exc_val, exc_tb):
        self.shutdown(wait=True)