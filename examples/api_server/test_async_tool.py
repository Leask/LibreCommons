#!/usr/bin/env python3
"""
Test script to verify async tool calling works correctly.
"""
import asyncio
import sys
import os

# Add the handler directory to the path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), 'handler'))

from agent import register_tool, _run_async_in_sync, create_chat

async def test_async_tool():
    """Test async tool function"""
    print("Testing async tool function...")
    return "Async tool executed successfully"

def test_sync_wrapper():
    """Test the sync wrapper for async tools"""
    print("Testing sync wrapper...")

    # Register the async tool
    register_tool(test_async_tool)

    # Create a chat instance
    chat = create_chat()

    # Test the tool
    try:
        response = chat.send_message("Test the async tool")
        print(f"Response: {response.text}")
        return True
    except Exception as e:
        print(f"Error: {e}")
        return False

if __name__ == "__main__":
    print("Testing async tool calling...")
    success = test_sync_wrapper()
    if success:
        print("✅ Test passed!")
    else:
        print("❌ Test failed!")
        sys.exit(1)
