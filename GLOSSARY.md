# On-Prem Model Delivery

How we deliver ML models to a customer's own server that may talk to only one of our domains.

## Language

**Model Hub**:
Our private service, on our one allowed domain, from which customers download models.
_Avoid_: model server, HubServer, registry

**Model Version**:
One published, never-changing release of a model, identified by a model name plus a version.
_Avoid_: model release, snapshot

**Manifest**:
The list of files in a Model Version, with each file's size and checksum.
_Avoid_: index, file list

**Assigned Version**:
The Model Version the Model Hub tells one customer's Inference Servers to serve; set per customer and model, changed to roll forward or back. Setting it is called an assignment (`model-hub assign`).
_Avoid_: target version, desired version

**Customer Token**:
The secret one customer uses to download models; it can be revoked without affecting other customers.
_Avoid_: API Key (that is the Inference Server's secret), password, SAS

**Inference Server**:
Our web service on the customer's server that loads one Model Version from a local folder and, depending on the model, classifies text or writes chat answers for the customer's applications.
_Avoid_: model server, prediction API

**API Key**:
The secret the customer's applications send to their Inference Server. Set by the customer on their own server; unrelated to the Customer Token, which is for downloading from the Model Hub.
_Avoid_: token (say Customer Token or API Key)
