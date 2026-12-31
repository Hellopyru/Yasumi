import numpy as np
from typing import List, Tuple

class ReLU:
    def forward(self, x: np.ndarray) -> np.ndarray:
        self.input = x
        return np.maximum(0, x)
        
    def backward(self, grad_output: np.ndarray, learning_rate: float) -> np.ndarray:
        grad_input = grad_output.copy()
        grad_input[self.input <= 0] = 0
        return grad_input

class Sigmoid:
    def forward(self, x: np.ndarray) -> np.ndarray:
        self.output = 1 / (1 + np.exp(-x))
        return self.output
        
    def backward(self, grad_output: np.ndarray, learning_rate: float) -> np.ndarray:
        return grad_output * self.output * (1 - self.output)

class DenseLayer:
    def __init__(self, input_size: int, output_size: int):
        self.weights = np.random.randn(input_size, output_size) * np.sqrt(2. / input_size)
        self.biases = np.zeros((1, output_size))
        
    def forward(self, x: np.ndarray) -> np.ndarray:
        self.input = x
        return np.dot(x, self.weights) + self.biases
        
    def backward(self, grad_output: np.ndarray, learning_rate: float) -> np.ndarray:
        grad_input = np.dot(grad_output, self.weights.T)
        grad_weights = np.dot(self.input.T, grad_output)
        grad_biases = np.sum(grad_output, axis=0, keepdims=True)
        
        self.weights -= learning_rate * grad_weights
        self.biases -= learning_rate * grad_biases
        
        return grad_input

class DeepNeuralEngine:
    """
    Yasumi's foundational Deep Learning Engine built natively on top of NumPy.
    Can be used to autonomously train miniature feed-forward networks (MLPs) 
    for pattern recognition on Yasumi's memory vectors.
    """
    def __init__(self):
        self.layers = []
        
    def add_layer(self, layer):
        self.layers.append(layer)
        
    def forward(self, x: np.ndarray) -> np.ndarray:
        for layer in self.layers:
            x = layer.forward(x)
        return x
        
    def backward(self, grad: np.ndarray, learning_rate: float) -> None:
        for layer in reversed(self.layers):
            grad = layer.backward(grad, learning_rate)
            
    def compute_loss(self, predicted: np.ndarray, target: np.ndarray) -> Tuple[float, np.ndarray]:
        loss = np.mean(np.square(target - predicted))
        grad = 2 * (predicted - target) / target.size
        return loss, grad
        
    def train(self, x_train: np.ndarray, y_train: np.ndarray, epochs: int = 100, learning_rate: float = 0.01):
        """
        Train the neural network using backpropagation (gradient descent).
        """
        for epoch in range(epochs):
            predicted = self.forward(x_train)
            loss, grad = self.compute_loss(predicted, y_train)
            self.backward(grad, learning_rate)
            
            if epoch % 10 == 0 or epoch == epochs - 1:
                print(f"[DeepNeuralEngine] Epoch {epoch}/{epochs} - Loss: {loss:.6f}")
