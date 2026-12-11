-- Headless PathOfBuilding-PoE2 bridge: one JSON request per stdin line,
-- one JSON response per stdout line. Run by src/pob/headless.py inside a
-- lua51.dll loaded through ctypes, with the working directory set to <PoB>/src.
-- PoB's own files are not modified; only the SimpleGraphic stubs are overridden.
--
-- Request:  {"id": 1, "cmd": "load_xml", "params": {...}}
-- Response: {"id": 1, "ok": true, "result": ...} | {"id": 1, "ok": false, "error": "..."}
-- On start the bridge sends {"id": 0, "ok": ..., "result"/"error": ...}.

local RUNTIME = os.getenv("POB2_RUNTIME")
local COMMANDS = os.getenv("POB2_MCP_COMMANDS")

package.path = RUNTIME .. "/lua/?.lua;" .. RUNTIME .. "/lua/?/init.lua;" .. package.path
package.cpath = RUNTIME .. "/?.dll;" .. package.cpath

arg = {} -- luajit.exe sets this; PoB's Main.lua reads arg[1] as an import link
local stdout = io.stdout
local json = require("dkjson")

-- stdout is the protocol channel: everything PoB prints goes to stderr.
function print(...)
	local parts = {}
	for i = 1, select("#", ...) do
		parts[i] = tostring((select(i, ...)))
	end
	io.stderr:write(table.concat(parts, "\t"), "\n")
end

local function send(id, ok, payload)
	local msg = { id = id, ok = ok }
	if ok then
		msg.result = payload
	else
		msg.error = tostring(payload)
	end
	stdout:write(json.encode(msg, { exception = function() return "null" end }), "\n")
	stdout:flush()
end

-- zlib through FFI: the headless stubs return "" for Inflate/Deflate.
local ffi = require("ffi")
ffi.cdef([[
typedef struct {
	const unsigned char *next_in; unsigned int avail_in; unsigned long total_in;
	unsigned char *next_out; unsigned int avail_out; unsigned long total_out;
	const char *msg; void *state; void *zalloc; void *zfree; void *opaque;
	int data_type; unsigned long adler; unsigned long reserved;
} z_stream;
const char *zlibVersion(void);
int inflateInit2_(z_stream *strm, int windowBits, const char *version, int stream_size);
int inflate(z_stream *strm, int flush);
int inflateEnd(z_stream *strm);
int deflateInit2_(z_stream *strm, int level, int method, int windowBits, int memLevel,
	int strategy, const char *version, int stream_size);
int deflate(z_stream *strm, int flush);
int deflateEnd(z_stream *strm);
]])
local zlib = ffi.load(RUNTIME .. "/zlib1.dll")
local CHUNK = 65536

local function zrun(strm, step, data, finish)
	local buf = ffi.new("unsigned char[?]", CHUNK)
	local out = {}
	strm.next_in = data
	strm.avail_in = #data
	repeat
		strm.next_out = buf
		strm.avail_out = CHUNK
		local rc = step(strm, finish)
		if rc ~= 0 and rc ~= 1 then -- Z_OK, Z_STREAM_END
			return nil, "zlib error " .. rc
		end
		out[#out + 1] = ffi.string(buf, CHUNK - strm.avail_out)
	until rc == 1 or (strm.avail_in == 0 and strm.avail_out ~= 0)
	return table.concat(out)
end

function Inflate(data)
	local strm = ffi.new("z_stream")
	-- 15 + 32: detect zlib or gzip header automatically
	if zlib.inflateInit2_(strm, 15 + 32, zlib.zlibVersion(), ffi.sizeof(strm)) ~= 0 then
		return nil, "inflateInit failed"
	end
	local out, err = zrun(strm, zlib.inflate, data, 0)
	zlib.inflateEnd(strm)
	return out, err
end

function Deflate(data, isGzip)
	local strm = ffi.new("z_stream")
	local bits = isGzip and 31 or 15
	if zlib.deflateInit2_(strm, 9, 8, bits, 8, 0, zlib.zlibVersion(), ffi.sizeof(strm)) ~= 0 then
		return nil, "deflateInit failed"
	end
	local out, err = zrun(strm, zlib.deflate, data, 4) -- Z_FINISH
	zlib.deflateEnd(strm)
	return out, err
end

-- HeadlessWrapper dofile()s the stubs and then Launch.lua; re-install our
-- Inflate/Deflate/GetTime right after the stubs load, before PoB starts.
local ourInflate, ourDeflate = Inflate, Deflate
local realDofile = dofile
function dofile(path, ...)
	local r = { realDofile(path, ...) }
	if path == "_SimpleGraphic.def.lua" then
		Inflate, Deflate = ourInflate, ourDeflate
		function GetTime()
			return math.floor(os.clock() * 1000)
		end
	end
	return unpack(r)
end

-- On a startup failure the wrapper prints promptMsg and waits on io.read:
-- that read would eat a protocol line, so neutralise it while loading.
local realRead = io.read
io.read = function() return nil end
local okWrap, wrapErr = pcall(realDofile, "HeadlessWrapper.lua")
io.read = realRead
dofile = realDofile

if not okWrap then
	send(0, false, "HeadlessWrapper failed: " .. tostring(wrapErr))
	return
end
if __mainObject__.promptMsg or not build then
	send(0, false, "PoB startup failed: " .. tostring(__mainObject__.promptMsg))
	return
end

if COMMANDS and COMMANDS ~= "" then
	local okCmd, cmdErr = pcall(realDofile, COMMANDS)
	if not okCmd then
		send(0, false, "commands.lua failed: " .. tostring(cmdErr))
		return
	end
end
MCPCommands = MCPCommands or {}

local function takePrompt()
	local msg = __mainObject__.promptMsg
	__mainObject__.promptMsg = nil
	-- drop colour codes (^7, ^xRRGGBB) and the "press Enter" footer
	return msg and (msg:gsub("%^x%x%x%x%x%x%x", ""):gsub("%^%d", ""):gsub("\nPress Enter.*", ""))
end

local handlers = {}

function handlers.ping()
	return { pong = true, version = launch.versionNumber }
end

function handlers.load_xml(params)
	if type(params.xml) ~= "string" or params.xml == "" then
		error("params.xml must be a non-empty string", 0)
	end
	loadBuildFromXML(params.xml, params.name or "headless")
	local prompt = takePrompt()
	collectgarbage("collect")
	if prompt then
		error("PoB rejected the build: " .. prompt, 0)
	end
	local out = build.calcsTab and build.calcsTab.mainOutput
	if not out then
		error("build loaded but PoB produced no calcs output", 0)
	end
	return { loaded = true, memory_kb = math.floor(collectgarbage("count")) }
end

-- The loaded build as PoB would save it (includes fresh PlayerStat lines).
function handlers.save_xml(params)
	return { xml = build:SaveDB(params.name or "headless") }
end

-- Plain numbers from mainOutput, by name (nil-safe).
function handlers.get_stats(params)
	local out = build.calcsTab and build.calcsTab.mainOutput
	if not out then
		error("no build loaded", 0)
	end
	local res = {}
	for _, k in ipairs(params.stats or {}) do
		local v = out[k]
		if type(v) == "number" or type(v) == "string" or type(v) == "boolean" then
			res[k] = v
		end
	end
	return res
end

local function dispatch(req)
	local h = handlers[req.cmd]
	if h then
		return h(req.params or {})
	end
	local c = MCPCommands[req.cmd]
	if not c then
		error("unknown command: " .. tostring(req.cmd), 0)
	end
	local res, err = c(req.params or {})
	if res == nil and err then
		error(err, 0)
	end
	return res
end

send(0, true, { ready = true, version = launch.versionNumber })

for line in io.lines() do
	if line:match("%S") then
		local req, _, decodeErr = json.decode(line)
		if type(req) ~= "table" then
			send(nil, false, "bad JSON: " .. tostring(decodeErr))
		elseif req.cmd == "quit" then
			send(req.id, true, { bye = true })
			break
		else
			local ok, res = pcall(dispatch, req)
			local prompt = takePrompt()
			if ok and prompt then
				ok, res = false, "PoB: " .. prompt
			end
			send(req.id, ok, res)
		end
	end
end
