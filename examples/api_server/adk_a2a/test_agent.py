#!/usr/bin/env python3
"""
Test script for AutoToolAgent
"""
import asyncio
import os
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

async def test_agent():
    """Test the AutoToolAgent functionality"""
    from root_agent.agent import root_agent
    
    print("🧪 Testing AutoToolAgent...")
    
    # Check if API key is available
    GOOGLE_API_KEY = os.getenv("GEMINI_API_KEY")
    if not GOOGLE_API_KEY:
        print("❌ Error: GEMINI_API_KEY environment variable not set")
        print("💡 Please set it in your .env file or environment")
        return
    
    try:
        # Initialize the agent
        print("🔄 Initializing agent...")
        await root_agent.initialize()
        
        # Test queries
        test_queries = [
            "查询关于CUDA的论文",
            "Find papers about machine learning",
            "Get metadata for paper 2506.08330",
            "What are the latest AI papers?"
        ]
        
        print("\n🧪 Running test queries...")
        for i, query in enumerate(test_queries, 1):
            print(f"\n--- Test {i}: {query} ---")
            try:
                response = await root_agent.process_message(query)
                print(f"Response: {response[:200]}...")  # Truncate for readability
            except Exception as e:
                print(f"❌ Error: {e}")
        
        print("\n✅ AutoToolAgent test completed!")
        
    except Exception as e:
        print(f"❌ Test failed: {e}")

async def main():
    """Main test function"""
    print("🚀 AutoToolAgent Test")
    print("=" * 50)
    
    # Test basic functionality
    await test_agent()
    
    # Ask if user wants to test interactive mode
    print("\n" + "=" * 50)
    response = input("Do you want to test interactive mode? (y/n): ").strip().lower()
    if response in ['y', 'yes']:
        from root_agent.agent import root_agent
        await root_agent.start_conversation()

if __name__ == "__main__":
    asyncio.run(main())
