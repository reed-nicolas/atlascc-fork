from atlascc.export import export
from my_code import MyModel, input_1, input_2  # your PyTorch model and two example inputs

export(MyModel(), [input_1, input_2], "out/exports/my_model")
