# A Compressed Sensing Approach for Distribution Matching 

Mohamad Dia<br>LTHC - EPFL, Lausanne, Switzerland<br>mohamad.dia@epfl.ch

Vahid Aref and Laurent Schmalen<br>Nokia - Bell Labs, Stuttgart, Germany<br>\{vahid.aref, laurent.schmalen\}@nokia-bell-labs.com


#### Abstract

In this work, we formulate the fixed-length distribution matching as a Bayesian inference problem. Our proposed solution is inspired from the compressed sensing paradigm and the sparse superposition (SS) codes. First, we introduce sparsity in the binary source via position modulation (PM). We then present a simple and exact matcher based on Gaussian signal quantization. At the receiver, the dematcher exploits the sparsity in the source and performs low-complexity dematching based on generalized approximate message-passing (GAMP). We show that GAMP dematcher and spatial coupling lead to an asymptotically optimal performance, in the sense that the rate tends to the entropy of the target distribution with vanishing reconstruction error in a proper limit. Furthermore, we assess the performance of the dematcher on practical Hadamardbased operators. A remarkable inherent feature of our proposed solution is the possibility to: $i$ ) perform matching at the symbol level (nonbinary); $i i$ ) perform joint channel coding and matching.


## I. INTRODUCTION

Distribution matching has recently attracted lots of attention in long-haul fiber optical communications. As an inverse of data compression, a distribution matcher maps a discrete memoryless source, namely i.i.d. Bernoulli $(1 / 2)$ bits, into a sequence of symbols distributed according to a target distribution. A dematcher is required to perform the inverse operation and recover the original source with a certain reliability.

As a primary application, distribution matching is used for probabilistic shaping $[1,2]$ in order to imitate the capacity achieving input distribution of the channel and increase the spectral efficiency. The distribution matching task in probabilistic shaping can be done at the bit level by introducing bias in the binary source followed by a high-order modulation scheme that yields nonuiform symbols. However, one can perform distribution matching at the symbol level by directly mapping the binary sequence into the desired symbols (e.g. nonuniform QAM symbols). Distribution matching is also used to achieve the capacity of asymmetric channels [3] and for rate adaptation [4].

Optimal variable-length distribution matching schemes with offline algorithms were proposed in [5-8]. A low-complexity online algorithm based on arithmetic coding was introduced in $[9,10]$. Variable-length schemes require large buffer sizes and suffer from error propagation and synchronization problems
[5]. Recently, an asymptotically optimal fixed-length and lowcomplexity distribution matcher was introduced in [11].

All the aforementioned schemes are lossless. However, their practical implementations require a separate forward error correction code to be added on top of the distribution matcher [2], which might incur a rate loss and error propagation for finite blocklengths. In this work, we propose a scheme which inherently performs joint channel coding and distribution matching. In particular, we formulate the fixedlength distribution matching as a Bayesian inference problem. The formulation is inspired from the compressed sensing paradiagm $[12,13]$ and sparse superposition (SS) codes [1417]. Moreover, we provide a low-complexity algorithm based on generalized approximate message-passing (GAMP) [18, 19] and spatial coupling. The proposed scheme is asymptotically optimal and it is motivated by the recent success of GAMP in quantized compressed sensing [20] and SS codes [21-23].

For the proposed scheme, the algorithmic performance under GAMP dematcher and the Bayes-optimal performance, under optimal dematcher, can be tracked by the state evolution (SE) and potential function. We show via SE analysis and numerical simulations that GAMP operates up to an "algorithmic rate" with a nonnegligible gap to the information theoretical rate. However, we illustrate that the GAMP dematcher on a spatially coupled version of the problem is asymptotically optimal in the blocklength, in the sense that the algorithmic rate saturates the Bayes-optimal performance which, in turn, tends to the entropy of the target distribution in a proper limit. Furthermore, unlike the existing approaches, the target distribution is attained for all blocklengths due to the simplicity of the matcher which is based on quantizing a Gaussian signal.

Bearing in mind practical implementations, we assess the performance of the dematcher on Hadmard-based operators that allow for substantial decrease in the complexity and memory needs. It is noteworthy to mention that our approach provides a single-shot solution by performing distribution matching at the symbol level in addition to the possibility of implementing joint channel coding on memoryless channels.

## II. Distribution Matching

In binary distribution matching, one is ideally interested in mapping a binary sequence $\mathbf{u} \in\{0,1\}^{m}$ with i.i.d. Bernoulli $(1 / 2)$ bits into another discrete sequence $\mathbf{y} \in \mathcal{A}^{M}$ having a target marginal distribution $P_{Y}$. The mapping is done such that $\mathbf{u}$ is perfectly reconstructed from $\mathbf{y}$. We call $\mathbf{u}$ the

source and $\mathbf{y}$ the target. Let $Y$ be the target random variable with alphabet $\mathcal{A}$ and distribution $P_{Y}$. The maximal achievable rate (or the information theoretical rate) of lossless distribution matching is given by

$$
R=\frac{m}{M} \leq H(Y)
$$

where $H(Y)$ is the entropy of $Y$. In the binary-to-binary case, $\mathbf{u}$ is mapped to another binary sequence $\mathbf{y} \in\{0,1\}^{M}$ with $M$ Bernoulli $\left(p^{*}\right)$ bits, where $p^{*}$ represents the target distribution.

Note that one can frame this problem as the inverse of the lossless source coding. Consequently, a natural approach to solve the distribution matching problem is to use variablelength prefix-free source coding schemes such as Huffman codes [5-8] or low-complexity arithmetic codes [9, 10]. In this case, perfect reconstruction is guaranteed for all blocklengths, while the distortion measure is defined to be the normalized Kullback-Leibler (KL) divergence between the matcher distribution and the target distribution [11]. As the blocklength increases, the rate of the aforementioned schemes tends to the maximal achievable rate (1) with vanishing normalized KL divergence between the matcher and target distributions. However, the main limitation of these schemes is the varying transmission rate. Recently, a fixed-rate approach based on constant composition arithmetic coding was introduced in [11].

Another approach to solve the distribution matching is to employ a forward error correcting code [3] as done in lossless source coding [24, 25]. In this approach, the target distribution can be matched while the distortion measure is the reconstruction error, between the original source and the reconstructed one, that vanishes in the blocklength. Although this approach might be erroneous at finite blocklengths, it remains very useful for many application scenarios because of its amenability to perform joint channel coding and matching. Following this second approach, we propose a solution that employs the SS codes for distribution matching and relies on the recent success of GAMP algorithm for such codes [21-23].

## III. COMPRESSED SENSING APPROACH

Our proposed solution, depicted in Fig. 1, employs the SS codes used for general channel [23] to perform distribution matching. One can formulate the distribution matching as a SS code on a deterministic nonlinear channel, and hence leverage the GAMP algorithm to perform the dematching. The GAMP dematcher identifies an effective channel, which can be a concatenation of the deterministic matcher (quantizer) with a noisy channel, over which the estimation is performed. Thus, distribution matching and channel coding can be jointly performed. In this work, we focus on the distribution matching part for symplicity. Hence, our channel is a quantization of a Gaussian signal that yields the target distribution. Note that in [21, 23], SS codes were used for forward error correction over general channel while other techniques [3] were proposed to perform the distribution matching task. The main contribution of this work is to show that SS codes can be used to perform distribution matching concurrently for any discrete alphabet.
![https://commons-storage.ii.inc/public/image_cache/b5/6d/b56dc123925ce99aa5d4ad0c65bf2bef62353713c6aedd6c6cf7a21beb543c57.jpg](https://commons-storage.ii.inc/public/image_cache/b5/6d/b56dc123925ce99aa5d4ad0c65bf2bef62353713c6aedd6c6cf7a21beb543c57.jpg)

Figure 1. The original source $\mathbf{u}$ is mapped to a sparse signal $\mathbf{s}$ through a PM modulator. A quantizer $\Phi(\cdot)$ is then applied to obtain the target sequence $\mathbf{y}$. The GAMP algorithm provides soft valued estimate $\hat{\mathbf{s}}$ of $\mathbf{s}$ in the MMSE sense. A simple hard decision (HD) scheme is used to provide the binary decoded message $\hat{\mathbf{s}}$ by setting the most biased component in each section of $\hat{\mathbf{s}}$ to 1 and the others to 0 . The reconstructed version $\hat{\mathbf{u}}$ of the original source $\mathbf{u}$ can be easily recovered from $\hat{\mathbf{s}}$ using PM demodulator.

## A. Matcher

In order to use the compressed sensing and AMP paradigms, we need to introduce sparsity in $\mathbf{u}$. This can be done via simple position modulation (PM) scheme (see Fig. 1). Take $m=L \log _{2}(B)$, with $B$ chosen to be a power of 2 . The original source can be seen as a vector made of $L$ sections, $\mathbf{u}=\left[\mathbf{u}_{1}, \ldots, \mathbf{u}_{L}\right]$, where each section $\mathbf{u}_{l}, l \in\{1, \ldots, L\}$ is a $\log _{2}(B)$-dimensional vector. We call $B$ the section size. The original source is then mapped to a sparse signal $\mathbf{s}$ made of $L$ sections. Each section $\mathbf{s}_{l}$ is a $B$-dimensional vector with a single nonzero component that is equal to 1 . The position of the non-zero component in $\mathbf{s}_{l}$ is specified by the binary representation of $\mathbf{u}_{l}$. For example if $B=4$ and $L=5$, a valid source is $\mathbf{u}=[00,01,11,10,01]$ which corresponds to $\mathbf{s}=[0001,0010,1000,0100,0010]$. We set $N=L B$.

A fixed coding matrix $\mathbf{F} \in \mathbb{R}^{M \times N}$ is taken with i.i.d real Gaussian entries distributed as $\mathcal{N}(0,1 / L)$. We use this matrix to obtain a codeword $\mathbf{z}=\mathbf{F s} \in \mathbb{R}^{M}$ with i.i.d. standard Gaussian entries. The matching task consists of quantizing the Gaussian codeword entries through a quantizer $\Phi(\cdot)$ acting componentwise with

$$
y_{i}=\Phi\left(z_{i}\right)=\Phi\left([\mathbf{F s}]_{i}\right), \quad i=1, \ldots, M
$$

such that the output is distributed according to a given target distribution. Note that one can look at $\Phi(\cdot)$ as a deterministic nonlinear channel leading to the target distribution.

For a general $q$-ary discrete target distributions (e.g. PAM or QAM symbols), the quantizer $\Phi$ uses biased $q$-quantiles of the Gaussian distribution for quantization. Specifically, let $Y$ be a discrete random variable with $q$-ary alphabet $\mathcal{A}=$ $\left\{a_{1}, \ldots, a_{q}\right\}$ and distribution $P_{Y}\left(a_{k}\right)=P_{k}(k \in\{1, \ldots, q\})$. The quantizer is defined by

$$
\Phi(z)=a_{k} \quad \text { if } z \in] c_{k-1}, c_{k}]
$$

with

$$
c_{k}= \begin{cases}-\infty & k=0 \\ Q^{-1}\left(1-\sum_{j=1}^{k} P_{j}\right) & k=1, \ldots, q\end{cases}
$$

where $Q^{-1}(\cdot)$ is the inverse of the Gaussian $Q$-function.

![https://commons-storage.ii.inc/public/image_cache/c2/6e/c26e7530ac3502fcd29f12df133f4b35b8f46903a84f1218de478a8dce2a7ec4.jpg](https://commons-storage.ii.inc/public/image_cache/c2/6e/c26e7530ac3502fcd29f12df133f4b35b8f46903a84f1218de478a8dce2a7ec4.jpg)

Figure 2. Quantization intervals of a standard Gaussian signal to nonuniform 4-PAM constellation $\mathcal{A}=\left\{a_{1}, a_{2}, a_{3}, a_{4}\right\}$ with $P_{Y}=[0.1,0.4,0.4,0.1]$.

Note that this simple matching operation ensures that the target distribution is attained for all blocklengths. The quantization intervals of a nonuniform 4-PAM constellation based on the cumulative distribution function of a standard Gaussian are shown in Fig. 2.

### *B. Dematcher*

The dematching task is to recover a sparse signal **s**, and hence **u**, from quantized random projections **y** as depicted in Fig. 1. The sparsity introduced in the signal by PM can be harnessed at the dematcher in a compressed sensing fashion. Namely, the dematching can be interpreted as a compressed sensing problem with structured sparsity. Consequently, the same algorithms and analysis tools used in compressed sensing theory, such as GAMP algorithm and SE, can be used for the dematching task as done for SS codes [15, 23]. For a Bernoulli(1/2) source and PM scheme, the sections of **s** are uniformly distributed over all the possible *B*-dimensional vectors with a single nonzero component that is equal to 1. The prior of each section is denoted by $p_0(\mathbf{s}_t)$.

In a Bayesian setting, the estimation of the signal **s**, based on the observed target **y** and a fixed matrix **F**, can be done in a minimum mean-square error (MMSE) sense or maximum a-posteriori (MAP) sense. This necessitates the computation of the posterior distribution of **s** given **y** and **F** on a dense graphical model. Therefore, one can use an iterative message-passing algorithm such as GAMP, which was first introduced in compressed sensing [18, 19] and then adapted to account for any structured *B*-dimensional prior distribution [15, 16, 23]. The GAMP algorithm uses Gaussian and quadratic approximations that yield a sequence of disjoint estimation problems under an *equivalent Gaussian noise*. The real physical channel appears in the computation of the moments of the equivalent Gaussian noise. The physical channel in our distribution matching problem is a deterministic highly nonlinear channel defined by the quantizer (2). Thus, the GAMP algorithm of [22, 23] can be adapted to act on such channel.

Algorithm 1 shows the steps of GAMP. This algorithm was first introduced in [19] and then adapted to the structured prior of SS codes in [22, 23]. The "○" symbol in Algorithm 1 indicates that the corresponding operator is taken componentwise (componentwise multiplication, square, inverse).

|  Algorithm 1 GAMP (y, F, B, t_max) | |
| --- | --- |
|  1: $\hat{\mathbf{s}}^{(0)}$ | |
|  2: $\boldsymbol{\sigma}^{(0)}$ | |
|  3: $\mathbf{x}^{(-1)}$ | |
|  4: $t$ | |
|  5: while $t < t_{\max }$ | |
|  6: $\boldsymbol{\eta}^{(t)}$ | |
|  7: $\mathbf{p}^{(t)}$ | |
|  8: $\mathbf{x}^{(t)}$ | |
|  9: $\boldsymbol{\zeta}^{(t)}$ | |
|  10: $\boldsymbol{\tau}^{(t)}$ | |
|  11: $\mathbf{r}^{(t)}$ | |
|  12: $\hat{\mathbf{s}}^{(t+1)}$ | |
|  13: $\boldsymbol{\sigma}^{(t+1)}$ | |
|  14: $t$ | |
|  return $\hat{\mathbf{s}}^{(t)}$ | |

Steps 8 and 9 of Algorithm 1 depend on the quantizer (2). For the *q*-ary quantizer given in (3) and (4), the *i**th* entry of $g_{\text{out}}$ and $f_{\text{out}}$ take the following forms respectively

$$ \begin{aligned} [g_{\text{out}}(\mathbf{p}, \mathbf{y}, \boldsymbol{\eta})]_i &= \frac{\sum_{k=1}^q \delta(y_i-a_k) \left( Q^{\prime}_{k-1}(p_i, \eta_i) - Q^{\prime}_k(p_i, \eta_i) \right)}{\sum_{k=1}^q \delta(y_i-a_k) \left( Q_{k-1}(p_i, \eta_i) - Q_k(p_i, \eta_i) \right)}, \ [f_{\text{out}}(\mathbf{p}, \mathbf{y}, \boldsymbol{\eta})]_i &= \left( [g_{\text{out}}(\mathbf{p}, \mathbf{y}, \boldsymbol{\eta})]_i \right)^2 \ -\frac{\sum_{k=1}^q \delta(y_i-a_k) \left( Q^{\prime \prime}_k-1(p_i, \eta_i) - Q^{\prime}_k(p_i, \eta_i) \right)}{\sum_{k=1}^q \delta(y_i-a_k) \left( Q_{k-1}(p_i, \eta_i) - Q_k(p_i, \eta_i) \right)}, \end{aligned} $$

for $i = 1, \ldots, M$, with

$$ \begin{cases} Q_k(p, \eta) = Q(\frac{c_k-p}{\sqrt{\eta}}) \ Q^{\prime}_k(p, \eta) = \frac{e^{-(c_k-p)^2 / (2\eta)}}{\sqrt{2\pi\eta}} \ Q^{\prime}_k(p, \eta) = Q^{\prime}_k(p, \eta) \frac{c_k-p}{\eta}, \end{cases} \tag{5} $$

$$
 \begin{cases} Q_k(p, \eta) = Q(\frac{c_k-p}{\sqrt{\eta}}) \\ Q^{\prime}_k(p, \eta) = \frac{e^{-(c_k-p)^2 / (2\eta)}}{\sqrt{2\pi\eta}} \\ Q^{\prime}_k(p, \eta) = Q^{\prime}_k(p, \eta) \frac{c_k-p}{\eta}, \end{cases} \tag{5} 
$$
where $Q(\cdot)$ is the first equation of (5) denotes the standard Gaussian *Q*-function while the $c_k$'s are given in (4). Steps 12 and 13 depend on the prior $p_0$. The function $g_{\text{in}}$ of step 12 acts on a *B*-dimensional sections and it is defined as follows

$$ [g_{\text{in}}(\mathbf{r}_l, \boldsymbol{\tau}_l)]_i = \left[ 1 + \sum_{j \neq i}^B \exp \left( \frac{2r_{lj} - 1}{2\eta_j} - \frac{2r_{li} - 1}{2\eta_i} \right) \right]^{-1}, $$

for $i = 1, \ldots, B$, where $\mathbf{r}_l$ is the *l**th* section ($l \in {1, \ldots, L}$) and $r_{lj}$ is the *i**th* component of that section.

The GAMP algorithm requires an exchange of $\mathcal{O}(N)$ messages. The complexity of computing each message is dominated by a matrix-vector multiplication. In fact, both the matcher and the GAMP dematcher involve matrix-vector multiplication. Hence, the worst case complexity, per message, is $\mathcal{O}(MN)$. This can be simplified using structured operators such as Fourier, wavelet or Hadamard. While random Gaussian matrices are mathematically more tractable and easier for analysis, the structured matrices provide practical advantages and more robust finite-length performance [26]. Hadamard-based matrices constructed as in [26], with random sub-sampled modes of the full Hadamard operator, allow to achieve a

![https://commons-storage.ii.inc/public/image_cache/e2/ad/e2adae58048559e0c95dd2d60eb915af9ffa20218f6ca60d435aee47684cccdc.jpg](https://commons-storage.ii.inc/public/image_cache/e2/ad/e2adae58048559e0c95dd2d60eb915af9ffa20218f6ca60d435aee47684cccdc.jpg)

Figure 3. The performance of GAMP at each iteration in terms of SER under Gaussian coding matrices. Left: binary-to-binary distribution matching with target p* = 1/4; the information theoretical rate of such scheme is R = h2(p*) = 0.8113. Right: binary to 4-ary distribution matching with target distribution Py = [0.1, 0.4, 0.3, 0.2]; the information theoretical rate of such scheme is R = H(Y) = 1.8464. We fix B = 4 and we simulate GAMP under various rates. As long as the rate is small enough (i.e. R < R_GAMP), GAMP (solid blue line) performs the dematching task up to a finite-length error floor that vanishes with L. As L increases, the GAMP performance coincides with the SE prediction (dotted red line) and the error floor vanishes.

Complexity of O(mln(N)) and drastically reduce the storage need. Note that using such matrices might necessitate fine tuning the quantizer (2) as the codeword's distribution deviates from Gaussian. Moreover, one would need to use other variants of AMP that are better suited to general matrices.

### IV. PERFORMANCE EVALUATION

An important aspect of GAMP algorithm is that its asymptotic performance can be analytically tracked at each iteration by the state evolution (SE) equation. SE is a simple recursion analogous to the density evolution used to track the performance of low-density parity-check (LDPC) codes on sparse graphical models. Moreover, the ultimate Bayes-optimal performance of our proposed scheme, i.e. the performance under optimal algorithm, can be obtained from the potential function [15, 23] inspired from statistical physics techniques. Note that the GAMP performance is typically assessed using the mean-square error (MSE) between s and s or the section error rate (SER) between s and s (i.e. the fraction of sections that are wrongly reconstructed, see Fig. 1 for s and s).

Numerical simulations as well as SE analysis show the following: for any fixed section size B, the GAMP algorithm exhibits asymptotically in L a "phase transition" at an algorithmic rate (or threshold) denoted by R_GAMP. Formally, R_GAMP is the maximum rate at which the GAMP algorithm performs the dematching task with vanishing reconstruction error. These observations are depicted in Fig. 3 for both binary-to-binary and binary to q-ary distribution matching with B = 4. Our empirical results shown in Fig. 3 confirm that the SE tracks the asymptotic performance of GAMP dematcher. An alternative way to see the phase transition behavior is presented in Fig. 4 where the final SER, after SE convergence, is plotted as a function of the rate for three different section sizes.

The empirical algorithmic rate R_GAMP, obtained from running GAMP on real instances, as well as the one obtained from the numerical SE analysis for the current "uncoupled" construction are shown on the upper curve of Fig. 6 for different

![https://commons-storage.ii.inc/public/image_cache/5a/8e/5a8e9fc03118922bf00802002fec688279e378aefa795a973938fc9916198c14.jpg](https://commons-storage.ii.inc/public/image_cache/5a/8e/5a8e9fc03118922bf00802002fec688279e378aefa795a973938fc9916198c14.jpg)

Figure 4. The performance of GAMP as predicted by the SE for binary to 4-ary distribution matching with target distribution Py = [0.1, 0.4, 0.3, 0.2]. We perform the SE analysis for three different section sizes. A sharp phase transition occurs for each section size: R_GAMP = 1.025 for B = 2, R_GAMP = 1.247 for B = 4, R_GAMP = 1.315 for B = 8. Note that although the gap to the information theoretical rate varies with B, a nonnegligible gap persists with the current construction as B increases.

![https://commons-storage.ii.inc/public/image_cache/f0/00/f00063412c8ac5a14c63b10240c81cf11d5c7ba7aa5541bb42451609d475e772.jpg](https://commons-storage.ii.inc/public/image_cache/f0/00/f00063412c8ac5a14c63b10240c81cf11d5c7ba7aa5541bb42451609d475e772.jpg)

Figure 5. A spatially coupled coding matrix F with L<sup>c</sup> × L<sup>c</sup> blocks. Besides the diagonal blocks, there are w<sub>k</sub> and w<sub>f</sub> off-diagonal blocks with nonzero elements representing the backward and forward coupling windows respectively. Each block is of dimension M × N except the blocks in the first block-row that have a dimension of ∂M × N, where ∂ represents the seed rate. Each nonzero block is composed of i.i.d. real Gaussian entries with zero mean and a certain variance such that the variances of each block-row add up to 1. The variances can be tuned in a uniform or nonuniform fashion using the coupling strength parameter J [15, 26].

Values of B. Under Gaussian coding matrices, the performance is accurately predicted by the SE for all values of B. Using Hadamard-based matrices incurs a small performance loss, in terms of R_GAMP, that vanishes with B. However, a gap to the information theoretical rate persists as B increases.

The gap to the information theoretical rate is due to the sub-optimality of GAMP, which is a low-complexity iterative algorithm. In order to predict the Bayes-optimal performance of our proposed scheme under optimal algorithm, which is computationally intractable, we use the potential function. Numerical simulations show that the Bayes-optimal rate (or potential threshold) denoted by R_opt approaches the information theoretical rate as the section size increases (see Fig. 6). Moreover, using a heuristic analysis of the potential function as in [15, 23], one can argue that R_opt indeed tends to the information theoretical rate as B → ∞.

An effective approach to boost the algorithmic performance of GAMP is to apply spatial coupling as done for capacity achieving SS codes [15, 26] (see Fig. 5 for the construction of

![https://commons-storage.ii.inc/public/image_cache/8a/34/8a343eace4f60726ec9789dfa4a139c9d87e4df905d448422238c76ffe9f4eae.jpg](https://commons-storage.ii.inc/public/image_cache/8a/34/8a343eace4f60726ec9789dfa4a139c9d87e4df905d448422238c76ffe9f4eae.jpg)

Figure 6. The distance between the algorithmic rate and H(Y) in dB as a function of the section size. Binary-to-binary distribution matching is performed with target p* = 1/4. For the uncoupled system: the gap to the information theoretical rate persists even with large section sizes (dotted line). The performance of GAMP under Gaussian matrices (circles) is accurately predicted by the SE analysis. Applying GAMP on Hadamard-based matrices (crosses) yields a small mismatch w.r.t. the SE prediction. This lack of SE accuracy for non-Gaussian matrices can be handled by using other variants of AMP. For the spatially coupled system: the algorithmic rate (green curve) follows the optimal rate (purple curve) that tends to H(Y). Spatial coupling is performed with the following coupling parameters: Lc = 32, Lr = 33, wg = 2, wf = 2, β = 1.2 and J = 0.1. The small mismatch between the purple and green curves is due to the finite length of coupling parameters. As the coupling parameters increase, the two curves coincide.

spatially coupled coding matrix). Spatial coupling significantly improves the performance and decreases the gap to H(Y). The gap can be made arbitrarily small by increasing B (see Fig. 6). Our SE simulations show that the algorithmic rate of the spatially coupled system denoted by RGAMP follows the Bayes-optimal rate, which tends to the information theoretical rate. Actually, one can show that the algorithmic rate of the spatially coupled system equals the Bayes-optimal rate in a proper limit as done for SS codes [21, 23]. This phenomenon turns to be quite general and it is coined threshold saturation.

## V. CONCLUSION

In this work, we present a novel formulation of the fixed-length distribution matching inspired from the SS codes and the compressed sensing paradigm. The proposed solution uses a low-complexity dematching based on the GAMP algorithm. We show that GAMP dematching along with spatial coupling yields asymptotically optimal performance. Moreover, we investigate practical scenarios using Hadamard-based operators. A notable aspect of the proposed solution is the amenability to perform joint channel coding and matching.

## REFERENCES

- [1] G. Forney, R. Gallager, G. Lang, F. Longstaff, and S. Qureshi, "Efficient modulation for band-limited channels," *IEEE Journal on Selected Areas in Communications*, vol. 2, no. 5, pp. 632–647, Sep 1984.
- [2] F. Steiner and G. Böcherer, "Comparison of geometric and probabilistic shaping with application to atsc 3.0," in *SCC 2017; 11th International ITG Conference on Systems, Communications and Coding*, Feb 2017, pp. 1–6.
- [3] M. Mondelli, R. Urbanke, and S. H. Hassani, "How to achieve the capacity of asymmetric channels," in *Communication, Control, and Computing (Allerton), 2014 52nd Annual Allerton Conference on*, Sep 2014, pp. 789–796.
- [4] D. J. C. MacKay, "Good error-correcting codes based on very sparse matrices," *IEEE Transactions on Information Theory*, vol. 45, no. 2, pp. 399–431, Mar 1999.
- [5] F. R. Kochischang and S. Pasupathy, "Optimal nonuniform signaling for gaussian channels," *IEEE Transactions on Information Theory*, vol. 39, no. 3, pp. 913–929, May 1993.
- [6] G. Ungerbueck, *Huffman Shaping*. Boston, MA: Springer US, 2002, pp. 299–313.
- [7] G. Böcherer and R. Mathar, "Matching dyadic distributions to channels," in *Data Compression Conference (DCC 2011)*, Snowbird, USA, Mar. 2011, pp. 23–32.
- [8] R. A. Amjad and G. Böcherer, "Fixed-to-variable length distribution matching," in *2013 IEEE International Symposium on Information Theory*, July 2013, pp. 1511–1515.
- [9] N. Cai, S. W. Ho, and R. W. Yeung, "Probabilistic capacity and optimal coding for asynchronous channel," in *2007 IEEE Information Theory Workshop*, Sept 2007, pp. 54–59.
- [10] N. Baur and G. Böcherer, "Arithmetic distribution matching," in *SCC 2015; 10th International ITG Conference on Systems, Communications and Coding*, Feb 2015, pp. 1–6.
- [11] P. Schulte and G. Böcherer, "Constant composition distribution matching," *IEEE Transactions on Information Theory*, vol. 62, no. 1, pp. 430–434, Jan 2016.
- [12] D. L. Donoho, "Compressed sensing," *IEEE Transactions on Information Theory*, vol. 52, no. 4, pp. 1289–1306, April 2006.
- [13] E. J. Candes and T. Tao, "Near-optimal signal recovery from random projections: Universal encoding strategies?" *IEEE Transactions on Information Theory*, vol. 52, no. 12, pp. 5406–5425, Dec 2006.
- [14] A. R. Barron and A. Joseph, "Toward fast reliable communication at rates near capacity with gaussian noise," in *2010 IEEE International Symposium on Information Theory*, June 2010, pp. 315–319.
- [15] J. Barbier and F. Krzakala, "Approximate message-passing decoder and capacity achieving sparse superposition codes," *IEEE Transactions on Information Theory*, vol. 63, no. 8, pp. 4894–4927, Aug 2017.
- [16] C. Rush, A. Greig, and R. Venkataramanan, "Capacity-achieving sparse superposition codes via approximate message passing decoding," *IEEE Transactions on Information Theory*, vol. 63, no. 3, pp. 1476–1500, March 2017.
- [17] J. Barbier, M. Dia, and N. Macris, "Proof of threshold saturation for spatially coupled sparse superposition codes," in *2016 IEEE International Symposium on Information Theory (ISIT)*, July 2016, pp. 1173–1177.
- [18] D. L. Donoho, A. Maleki, and A. Montanari, "Message-passing algorithms for compressed sensing," *Proceedings of the National Academy of Sciences*, vol. 106, no. 45, pp. 18 914–18 919, 2009.
- [19] S. Rangan, "Generalized approximate message passing for estimation with random linear mixing," *arXiv preprint arXiv:1010.5141*, 2012.
- [20] U. S. Kamilov, V. K. Goyal, and S. Rangan, "Message-passing dequantization with applications to compressed sensing," *IEEE Transactions on Signal Processing*, vol. 60, no. 12, pp. 6270–6281, Dec 2012.
- [21] J. Barbier, M. Dia, and N. Macris, "Threshold saturation of spatially coupled sparse superposition codes for all memoryless channels," in *2016 IEEE Information Theory Workshop (ITW)*, Sept 2016, pp. 76–80.
- [22] E. Biyik, J. Barbier, and M. Dia, "Generalized approximate message-passing decoder for universal sparse superposition codes," in *2017 IEEE International Symposium on Information Theory (ISIT)*, June 2017, pp. 1593–1597.
- [23] J. Barbier, M. Dia, and N. Macris, "Universal sparse superposition codes with spatial coupling and gamp decoding," *arXiv preprint arXiv:1707.04203*, 2017.
- [24] G. Caire, S. Shamai, and S. Verdu, "Lossless data compression with error correcting codes," in *2003 IEEE International Symposium on Information Theory (ISIT)*, June 2013, pp. 22–26.
- [25] H. S. Cronie and S. B. Korada, "Lossless source coding with polar codes," in *2010 IEEE International Symposium on Information Theory*, June 2010, pp. 904–908.
- [26] J. Barbier, C. Schülke, and F. Krzakala, "Approximate message-passing with spatially coupled structured operators, with applications to compressed sensing and sparse superposition codes," *Journal of Statistical Mechanics: Theory and Experiment*, vol. 2015, no. 5, p. P05013, 2015.