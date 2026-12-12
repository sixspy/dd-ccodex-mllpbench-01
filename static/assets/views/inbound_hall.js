(function () {
  window.InboundHallView = {
    props: ["tokenReady"],
    emits: ["ingested"],
    data: function () {
      return {
        payload: "",
        facility: "LAB",
        busy: false,
        lastReport: null,
        hexPreview: "",
        queue: null,
        // MLLP 原始字节投递（base64）与帧界齐套预览
        rawB64: "",
        framePreview: null,
        bytesBusy: false,
        bytesError: "",
        bytesTally: null,
      };
    },
    mounted: function () {
      this.refreshQueue();
    },
    methods: {
      refreshQueue: async function () {
        const res = await window.MllpApi.queueStats();
        if (res.status === 200) {
          this.queue = res.data;
        }
      },
      submit: async function () {
        if (!this.payload.trim()) {
          return;
        }
        this.busy = true;
        const res = await window.MllpApi.ingestText(this.payload, this.facility);
        this.busy = false;
        if (res.status === 200 && res.data.report) {
          this.lastReport = res.data.report;
          this.$emit("ingested");
          this.refreshQueue();
        }
      },
      loadSample: async function () {
        this.busy = true;
        const res = await window.MllpApi.ingestSample();
        this.busy = false;
        if (res.data && res.data.payload_text) {
          this.payload = res.data.payload_text;
          this.lastReport = res.data.report;
          this.$emit("ingested");
          this.refreshQueue();
        }
      },
      // 只做帧界预览，不落任何册：缺起始块残帧必须红灯，不得挂齐套绿标
      previewRaw: async function () {
        const b64 = this.rawB64.trim();
        if (!b64) {
          return;
        }
        this.bytesError = "";
        this.framePreview = null;
        try {
          const res = await window.MllpApi.ingestPreview(b64);
          if (res.status === 200) {
            this.framePreview = res.data;
          } else {
            this.bytesError = "预览失败：" + (res.data && res.data.detail ? res.data.detail : res.status);
          }
        } catch (err) {
          this.bytesError = "base64 非法或服务不可达";
        }
      },
      // 正式投递原始 MLLP 字节；残帧进拒收廊、好帧进落地册，返回两册核算
      submitRaw: async function () {
        const b64 = this.rawB64.trim();
        if (!b64) {
          return;
        }
        this.bytesBusy = true;
        this.bytesError = "";
        this.framePreview = null;
        try {
          const res = await window.MllpApi.ingestBytes(b64, this.facility);
          if (res.status === 200) {
            this.framePreview = res.data.frame_preview;
            this.lastReport = (res.data.reports || [])[0] || this.lastReport;
            this.bytesTally = res.data.tally;
            this.$emit("ingested");
            this.refreshQueue();
          } else {
            this.bytesError = "投递失败：" + (res.data && res.data.detail ? res.data.detail : res.status);
          }
        } catch (err) {
          this.bytesError = "base64 非法或服务不可达";
        }
        this.bytesBusy = false;
      },
    },
    template: `
    <section class="panel inbound-hall">
      <header>
        <h2>入站大厅</h2>
        <p class="muted">粘贴 HL7 文本或加载样本 ORU，经 MLLP 逻辑落册。</p>
      </header>
      <div class="queue-banner" v-if="queue">
        在途深度：{{ queue.depth }}
        <span :class="queue.soft_green ? 'pill ok' : 'pill warn'">软阈 {{ queue.soft_limit }}</span>
      </div>
      <label>发送设施</label>
      <select v-model="facility">
        <option value="LAB">检验 LAB</option>
        <option value="REG">挂号 REG</option>
        <option value="RIS">放射 RIS</option>
      </select>
      <label>HL7 载荷</label>
      <textarea v-model="payload" rows="8" placeholder="MSH|..."></textarea>
      <div class="actions">
        <button :disabled="busy" @click="submit">提交入站</button>
        <button class="secondary" :disabled="busy" @click="loadSample">注入样本 ORU</button>
      </div>

      <div class="raw-block">
        <h3>MLLP 原始字节（base64）</h3>
        <p class="muted">缺起始块 0x0B 的无头残帧在此红灯预警，并精准进拒收廊，不落正式册。</p>
        <textarea v-model="rawB64" rows="3" placeholder="base64 编码的 MLLP 字节流（含 0x0B / 0x1C0x0D）"></textarea>
        <div class="actions">
          <button :disabled="bytesBusy" @click="previewRaw">帧界预览（不落册）</button>
          <button class="secondary" :disabled="bytesBusy" @click="submitRaw">正式投递</button>
        </div>
        <p class="error" v-if="bytesError">{{ bytesError }}</p>
        <div v-if="framePreview" class="frame-verdict" :class="framePreview.frame_complete ? 'verdict-ok' : 'verdict-bad'">
          <span class="pill" :class="framePreview.frame_complete ? 'ok' : 'warn'">
            {{ framePreview.frame_complete ? "齐套可签收" : "帧界不合规·禁签收" }}
          </span>
          <span>完备帧 {{ framePreview.frames }} · 无头残帧 {{ framePreview.headless_fragments }} · 流尾 {{ framePreview.leftover_bytes }}B</span>
          <ul v-if="framePreview.headless && framePreview.headless.length" class="headless-list">
            <li v-for="(h, i) in framePreview.headless" :key="i">
              残帧@{{ h.offset }}（{{ h.byte_length }}B）：{{ h.reason }} · hex {{ h.hex_head }}…
            </li>
          </ul>
        </div>
        <div v-if="bytesTally" class="tally-box">
          本批核算：落地册 +{{ bytesTally.landed_delta }} ｜ 拒收廊 +{{ bytesTally.rejected_delta }} ｜ 残帧 {{ bytesTally.headless_fragments }}
        </div>
      </div>

      <div v-if="lastReport" class="report-box">
        <h3>最近报告</h3>
        <p>控制号：{{ lastReport.control_id || '（无控制号）' }}</p>
        <p>状态：{{ lastReport.status }}</p>
        <p>问题：{{ $root.fmtIssues(lastReport.issues) }}</p>
      </div>
    </section>
    `,
  };
})();
