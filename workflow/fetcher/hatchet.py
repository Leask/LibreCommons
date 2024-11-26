from hatchet_sdk import Hatchet
from dotenv import load_dotenv
load_dotenv()  # we'll use dotenv to load the required Hatchet and OpenAI api keys

hatchet = Hatchet(debug=True)
