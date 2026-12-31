import numpy as np
import math
from typing import Callable, Any

class LogicCalculusEngine:
    """
    Yasumi's foundational mathematical reasoning engine.
    Equipped with numerical calculus, logarithmic modeling, and Boolean Logic solving.
    """

    @staticmethod
    def evaluate_boolean_logic(conditions: list[bool], gate: str = "AND") -> bool:
        """
        Solves Boolean logic states.
        Determines mathematical absolute success for autonomous loops.
        """
        if gate.upper() == "AND":
            return all(conditions)
        elif gate.upper() == "OR":
            return any(conditions)
        elif gate.upper() == "XOR":
            return sum(conditions) == 1
        return False

    @staticmethod
    def logarithmic_intensity(x: float, base: float = math.e) -> float:
        """
        Calculates the logarithmic intensity of a data point or task complexity.
        """
        if x <= 0:
            return 0.0
        return math.log(x, base)

    @staticmethod
    def numerical_derivative(f: Callable[[float], float], x: float, h: float = 1e-5) -> float:
        """
        Computes the instantaneous rate of change (derivative) of a function at x
        using the central difference mathematical method.
        """
        return (f(x + h) - f(x - h)) / (2 * h)

    @staticmethod
    def numerical_integration(f: Callable[[float], float], a: float, b: float, n: int = 1000) -> float:
        """
        Computes the definite integral of function f from a to b 
        using Simpson's mathematical rule.
        """
        if n % 2 == 1:
            n += 1
        h = (b - a) / n
        s = f(a) + f(b)
        
        for i in range(1, n, 2):
            s += 4 * f(a + i * h)
        for i in range(2, n-1, 2):
            s += 2 * f(a + i * h)
            
        return s * h / 3


    @staticmethod
    def artificial_neuron(x: list[float], w: list[float], b: float, activation: str = "sigmoid") -> float:
        """
        Pillar 1: The Neural Foundation (Pattern Recognition)
        Calculates a weighted sum of inputs plus bias, passed through an activation function:
            y_hat = σ(Σ w_i x_i + b)
        """
        xv = np.asarray(x, dtype=np.float64)
        wv = np.asarray(w, dtype=np.float64)
        z = float(np.dot(wv, xv)) + float(b)

        if activation.lower() == "relu":
            return max(0.0, z)
        else:
            z_clipped = np.clip(z, -60.0, 60.0)
            return float(1.0 / (1.0 + np.exp(-z_clipped)))

    @staticmethod
    def gradient_descent_step(w_old: list[float], grad_L_w: list[float], eta: float = 0.01) -> list[float]:
        """
        Pillar 2: The Mathematical Engine (Optimization)
        Minimizes loss using gradient descent weight update:
            w_new = w_old - η * (∂L/∂w)
        """
        w_vec = np.asarray(w_old, dtype=np.float64)
        g_vec = np.asarray(grad_L_w, dtype=np.float64)
        w_new = w_vec - eta * g_vec
        return [float(v) for v in w_new]

    @staticmethod
    def scaled_dot_product_attention(Q: list[list[float]], K: list[list[float]], V: list[list[float]]) -> tuple[list[list[float]], list[list[float]]]:
        """
        Pillar 3: Transformer Scaled Dot-Product Attention
            Attention(Q, K, V) = softmax(Q Kᵀ / √d_k) · V
        """
        from core.attention import attention
        output, weights = attention(np.asarray(Q), np.asarray(K), np.asarray(V))
        return output.tolist(), weights.tolist()
