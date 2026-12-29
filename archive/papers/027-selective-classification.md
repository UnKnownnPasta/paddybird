---
id: 027
title: "Selective Classification for Deep Neural Networks"
authors: "Yonatan Geifman, Ran El-Yaniv"
year: 2017
venue: "NeurIPS 2017 (NIPS 2017)"
link: https://arxiv.org/abs/1705.08500
code: none
category: trust-calibration
era: historical
tags: [selective-prediction, abstention, reject-option, risk-coverage, guarantees, softmax-response]
verified: "2026-10-29 full text of arXiv PDF; earlier 2026-10-04 via arXiv and NeurIPS page"
takeaway: "Picks an abstention threshold from a target risk with a statistical guarantee on held-out data, trading coverage for reliability (2% ImageNet top-5 error at about 60% coverage); related work only, since Paddybird answers every unit and reports P_u instead"
read_depth: "abstract (abstract page, metadata, README or official page only; some summaries partly from background knowledge (see verified)"
---

# Selective Classification for Deep Neural Networks

## Problem
Deep classifiers always answer, even when they are unsure. In mission-critical settings it is better to let the model decline some inputs so that the answers it does give meet a guaranteed error rate.

## Approach
Given an already trained network, the method adds a reject option driven by a confidence function (the paper considers the maximum softmax response and MC-dropout based scores). A user specifies a desired risk (error on accepted inputs) and a confidence level; using a labelled held-out set, the algorithm searches for the threshold on the confidence score that guarantees, with high probability, that the risk on accepted inputs will not exceed the target. Coverage (the fraction of inputs answered) is whatever remains after meeting that constraint. The underlying framing is the risk-coverage trade-off.

## Data and benchmarks
CIFAR-10, CIFAR-100 and ImageNet with standard pretrained architectures.

## Key results
On ImageNet the authors report 2% top-5 error guaranteed with 99.9% probability while still answering almost 60% of the test set (per the arXiv abstract and the NeurIPS poster page). Softmax response was a strong and cheap confidence function in their experiments.

## Limitations
The guarantee holds only if test data comes from the same distribution as the held-out calibration set. The quality of selection is capped by the confidence function: a poorly ranked score yields low coverage. Calibration sets must be large enough for tight bounds at low risk levels. The method addresses classification only.

## What it means for Paddybird
- Background only: Paddybird has no answer-versus-abstain threshold, because every unit gets a call. The idea to keep is measuring error rates on labelled events not used for fitting, instead of tuning by hand.
- Plot the wrong-call rate against the stated confidence for each instrument and report it on the evidence card methodology page, so users see how often Paddybird is wrong at each confidence level.
- Keep a separate calibration set per region and season; the guarantee breaks under distribution shift, which is exactly what monsoon versus dry imagery introduces.
- The confidence function matters more than the threshold: rank quality features such as cloud fraction, SAR incidence angle and margin from the water threshold, not just raw model scores.

## Full-text check (2026-10-29)
Read the full arXiv PDF text.
- The paper defines coverage, risk and the risk-coverage curve, and the SGR algorithm that guarantees a risk bound. It does not define the area under the risk-coverage curve (AURC). AURC is defined in Geifman, Uziel and El-Yaniv, ICLR 2019 (arXiv 1805.08206), whose full text states it and the normalised E-AURC. The draft now cites both.
- The headline result (2% top-5 error guaranteed with 99.9% probability at about 60% coverage on ImageNet) is stated in the abstract and Section 5. It assumes test data are drawn from the same distribution as the calibration set.
