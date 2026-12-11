module fsm(clk, rst, go, stop, state, busy);
  input clk;
  input rst;
  input go;
  input stop;
  output reg [2:0] state;
  output busy;
  localparam S_IDLE = 3'd0;
  localparam S_RUN = 3'd1;
  localparam S_WAIT = 3'd2;
  localparam S_DONE = 3'd3;
  reg [2:0] nstate;
  always @(*) begin
    nstate = state;
    case (state)
      S_IDLE: if (go) nstate = S_RUN;
      S_RUN: if (stop) nstate = S_WAIT;
      S_WAIT: nstate = S_DONE;
      S_DONE: nstate = S_IDLE;
      default: nstate = S_IDLE;
    endcase
  end
  always @(posedge clk or posedge rst) begin
    if (rst) state <= S_IDLE;
    else state <= nstate;
  end
  assign busy = (state == S_RUN) || (state == S_WAIT);
endmodule
