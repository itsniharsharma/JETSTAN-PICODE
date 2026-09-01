
import json
import pickle
from pathlib import Path

import numpy as np
import tensorflow as tf
from tensorflow import keras
from tensorflow.keras import layers


# ============================================================
# CONSTANTS
# ============================================================

N_CYCLES = 3
N_FEATURES = 9

CHARGE_LENGTH = 582
DISCHARGE_LENGTH = 179

CNN_FILTERS = 32
CHARGE_KERNEL = 83
DISCHARGE_KERNEL = 21

WEIGHTS_FILE = (
    "OptiCNN_SLSTM_B0005.weights.h5"
)

SCALER_FILE = (
    "feature_scaler.pkl"
)

CONFIG_FILE = (
    "model_config.json"
)


# ============================================================
# MODEL
# ============================================================

def build_model():
    """
    Reconstruct the exact CPU-compatible
    OptiCNN-SLSTM architecture.
    """

    charging_input = keras.Input(
        shape=(
            N_CYCLES,
            CHARGE_LENGTH,
            N_FEATURES
        ),
        dtype=tf.float32,
        name="charging_input"
    )

    discharging_input = keras.Input(
        shape=(
            N_CYCLES,
            DISCHARGE_LENGTH,
            N_FEATURES
        ),
        dtype=tf.float32,
        name="discharging_input"
    )

    # --------------------------------------------------------
    # Reshape
    # --------------------------------------------------------

    charge_seq = layers.Reshape(
        (
            N_CYCLES * CHARGE_LENGTH,
            N_FEATURES
        ),
        name="charge_temporal_sequence"
    )(charging_input)

    discharge_seq = layers.Reshape(
        (
            N_CYCLES * DISCHARGE_LENGTH,
            N_FEATURES
        ),
        name="discharge_temporal_sequence"
    )(discharging_input)

    # --------------------------------------------------------
    # CNN
    # --------------------------------------------------------

    charge_cnn = layers.Conv1D(
        filters=CNN_FILTERS,
        kernel_size=CHARGE_KERNEL,
        padding="same",
        activation="relu",
        name="CNN_Charging"
    )(charge_seq)

    discharge_cnn = layers.Conv1D(
        filters=CNN_FILTERS,
        kernel_size=DISCHARGE_KERNEL,
        padding="same",
        activation="relu",
        name="CNN_Discharging"
    )(discharge_seq)

    # --------------------------------------------------------
    # LSTM 100
    # --------------------------------------------------------

    charge_lstm_100 = layers.LSTM(
        100,
        return_sequences=True,
        return_state=True,
        name="Charge_LSTM_100"
    )

    discharge_lstm_100 = layers.LSTM(
        100,
        return_sequences=True,
        return_state=True,
        name="Discharge_LSTM_100"
    )

    charge_x, charge_h, charge_c = (
        charge_lstm_100(charge_cnn)
    )

    discharge_x, discharge_h, discharge_c = (
        discharge_lstm_100(
            discharge_cnn,
            initial_state=[
                charge_h,
                charge_c
            ]
        )
    )

    # --------------------------------------------------------
    # Dropout
    # --------------------------------------------------------

    charge_x = layers.Dropout(
        0.2,
        name="dropout_1"
    )(charge_x)

    discharge_x = layers.Dropout(
        0.2,
        name="dropout_3"
    )(discharge_x)

    # --------------------------------------------------------
    # LSTM 80
    # --------------------------------------------------------

    charge_lstm_80 = layers.LSTM(
        80,
        return_sequences=True,
        return_state=True,
        name="Charge_LSTM_80"
    )

    discharge_lstm_80 = layers.LSTM(
        80,
        return_sequences=True,
        return_state=True,
        name="Discharge_LSTM_80"
    )

    charge_x, charge_h, charge_c = (
        charge_lstm_80(charge_x)
    )

    discharge_x, discharge_h, discharge_c = (
        discharge_lstm_80(
            discharge_x,
            initial_state=[
                charge_h,
                charge_c
            ]
        )
    )

    # --------------------------------------------------------
    # Dropout
    # --------------------------------------------------------

    charge_x = layers.Dropout(
        0.2,
        name="dropout_2"
    )(charge_x)

    discharge_x = layers.Dropout(
        0.2,
        name="dropout_4"
    )(discharge_x)

    # --------------------------------------------------------
    # LSTM 60
    # --------------------------------------------------------

    charge_lstm_60 = layers.LSTM(
        60,
        return_sequences=True,
        return_state=True,
        name="Charge_LSTM_60"
    )

    discharge_lstm_60 = layers.LSTM(
        60,
        return_sequences=False,
        return_state=True,
        name="Discharge_LSTM_60"
    )

    charge_x, charge_h, charge_c = (
        charge_lstm_60(charge_x)
    )

    discharge_x, discharge_h, discharge_c = (
        discharge_lstm_60(
            discharge_x,
            initial_state=[
                charge_h,
                charge_c
            ]
        )
    )

    # --------------------------------------------------------
    # Output
    # --------------------------------------------------------

    soh = layers.Dense(
        1,
        name="SoH"
    )(discharge_x)

    model = keras.Model(
        inputs=[
            charging_input,
            discharging_input
        ],
        outputs=soh,
        name="OptiCNN_SLSTM"
    )

    return model


# ============================================================
# LOAD DEPLOYMENT MODEL
# ============================================================

class SoHModel:

    def __init__(self, model_dir):

        self.model_dir = Path(model_dir)

        self.weights_path = (
            self.model_dir / WEIGHTS_FILE
        )

        self.scaler_path = (
            self.model_dir / SCALER_FILE
        )

        self.config_path = (
            self.model_dir / CONFIG_FILE
        )

        if not self.weights_path.exists():
            raise FileNotFoundError(
                self.weights_path
            )

        if not self.scaler_path.exists():
            raise FileNotFoundError(
                self.scaler_path
            )

        if not self.config_path.exists():
            raise FileNotFoundError(
                self.config_path
            )

        # ----------------------------------------------------
        # Scaler
        # ----------------------------------------------------

        with open(
            self.scaler_path,
            "rb"
        ) as f:

            self.scaler = pickle.load(f)

        # ----------------------------------------------------
        # Configuration
        # ----------------------------------------------------

        with open(
            self.config_path,
            "r"
        ) as f:

            self.config = json.load(f)

        # ----------------------------------------------------
        # Exact model
        # ----------------------------------------------------

        self.model = build_model()

        # Build variables
        self.model(
            [
                tf.zeros(
                    (
                        1,
                        N_CYCLES,
                        CHARGE_LENGTH,
                        N_FEATURES
                    ),
                    dtype=tf.float32
                ),
                tf.zeros(
                    (
                        1,
                        N_CYCLES,
                        DISCHARGE_LENGTH,
                        N_FEATURES
                    ),
                    dtype=tf.float32
                )
            ],
            training=False
        )

        # Load trained weights
        self.model.load_weights(
            self.weights_path
        )

        # CPU-only inference
        self.device = "/CPU:0"


    # ========================================================
    # NORMALIZATION
    # ========================================================

    def normalize_features(
        self,
        charge,
        discharge
    ):

        charge = np.asarray(
            charge,
            dtype=np.float32
        )

        discharge = np.asarray(
            discharge,
            dtype=np.float32
        )

        original_charge_shape = (
            charge.shape
        )

        original_discharge_shape = (
            discharge.shape
        )

        charge_flat = charge.reshape(
            -1,
            N_FEATURES
        )

        discharge_flat = discharge.reshape(
            -1,
            N_FEATURES
        )

        charge_scaled = (
            self.scaler.transform(
                charge_flat
            )
        )

        discharge_scaled = (
            self.scaler.transform(
                discharge_flat
            )
        )

        charge_scaled = (
            charge_scaled.reshape(
                original_charge_shape
            )
        )

        discharge_scaled = (
            discharge_scaled.reshape(
                original_discharge_shape
            )
        )

        return (
            charge_scaled.astype(
                np.float32
            ),
            discharge_scaled.astype(
                np.float32
            )
        )


    # ========================================================
    # PREDICTION
    # ========================================================

    def predict(
        self,
        charge,
        discharge,
        already_normalized=False
    ):

        charge = np.asarray(
            charge,
            dtype=np.float32
        )

        discharge = np.asarray(
            discharge,
            dtype=np.float32
        )

        # ----------------------------------------------------
        # Accept either:
        #
        # (3, 582, 9)
        # (3, 179, 9)
        #
        # or:
        #
        # (1, 3, 582, 9)
        # (1, 3, 179, 9)
        # ----------------------------------------------------

        if charge.shape == (
            3,
            582,
            9
        ):

            charge = charge[None, ...]

        if discharge.shape == (
            3,
            179,
            9
        ):

            discharge = discharge[None, ...]

        expected_charge = (
            1,
            3,
            582,
            9
        )

        expected_discharge = (
            1,
            3,
            179,
            9
        )

        if charge.shape != expected_charge:

            raise ValueError(
                f"Charge shape must be "
                f"{expected_charge}, "
                f"got {charge.shape}"
            )

        if discharge.shape != expected_discharge:

            raise ValueError(
                f"Discharge shape must be "
                f"{expected_discharge}, "
                f"got {discharge.shape}"
            )

        # ----------------------------------------------------
        # Scale
        # ----------------------------------------------------

        if not already_normalized:

            charge, discharge = (
                self.normalize_features(
                    charge,
                    discharge
                )
            )

        # ----------------------------------------------------
        # CPU inference
        # ----------------------------------------------------

        with tf.device(self.device):

            prediction = self.model(
                [
                    tf.convert_to_tensor(
                        charge,
                        dtype=tf.float32
                    ),
                    tf.convert_to_tensor(
                        discharge,
                        dtype=tf.float32
                    )
                ],
                training=False
            )

        soh = float(
            np.asarray(
                prediction
            ).reshape(-1)[0]
        )

        return soh
