from fastapi import FastAPI
from pydantic import BaseModel
import torch
from transformers import BertTokenizer, BertForSequenceClassification

# Load the tokenizer and model from a local directory
tokenizer = BertTokenizer.from_pretrained("./local_model")
model = BertForSequenceClassification.from_pretrained("./local_model")

class TextInput(BaseModel):
    text: str

class ClassificationResult(BaseModel):
    label: str
    score: float

def classify_text(text: str) -> ClassificationResult:
    # Tokenize the input text
    inputs = tokenizer(text, return_tensors="pt")
    
    # Move tensors to the same device as the model
    device = next(model.parameters()).device
    inputs = {k: v.to(device) for k, v in inputs.items()}
    
    # Get predictions
    with torch.no_grad():
        outputs = model(**inputs)
    
    # Convert logits to probabilities
    probs = torch.nn.functional.softmax(outputs.logits, dim=-1)
    
    # Get the predicted label and confidence score
    predicted_class = torch.argmax(probs).item()
    confidence_score = probs[0][predicted_class].item()
    
    # Map the predicted class index to a label string
    # Replace this with your actual label mapping
    labels = ["negative", "positive"]  # Example labels
    predicted_label = labels[predicted_class]
    
    return ClassificationResult(label=predicted_label, score=confidence_score)

app = FastAPI()

@app.post("/classify")
async def classify_endpoint(input_data: TextInput) -> ClassificationResult:
    return classify_text(input_data.text)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
