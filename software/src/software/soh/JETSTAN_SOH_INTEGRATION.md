JETSTAN SOH DEPLOYMENT
======================

Model:
OptiCNN-SLSTM B0005

Runtime:
TensorFlow / Keras CPU

GPU:
Not required

ONNX:
Not required

Model parameters:
319,997


INPUT CONTRACT
--------------

charging_input:
    shape = (1, 3, 582, 9)
    dtype = float32

discharging_input:
    shape = (1, 3, 179, 9)
    dtype = float32


FEATURE ORDER
-------------

1. QC
2. QD
3. IR
4. Tmax
5. Tmin
6. Tavg
7. chargetime
8. cycle_number
9. Time


WINDOWING
---------

Three consecutive cycles are required.

Window stride:
1 cycle


PREPROCESSING
-------------

StandardScaler.

Scaler:
feature_scaler.pkl


MODEL
-----

Weights:
OptiCNN_SLSTM_B0005.weights.h5

Inference:
inference.py


IMPORTANT
---------

The deployed model expects the nine paper-derived features.

Jetstan live telemetry must therefore be transformed
into the exact feature representation before inference.

Do NOT feed raw dashboard telemetry directly into
the model.

Do NOT retrain or alter the packaged weights during
integration.


OUTPUT
------

Model output:
SoH

Internal representation:
0.0 - 1.0 approximately

Dashboard representation:
multiply by 100 to display percentage.


VERIFICATION
------------

The deployment package was independently extracted
and executed successfully from a clean directory.

The packaged weights were verified identical to the
trained model weights.

CPU inference was verified successfully.
