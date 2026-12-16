-- Build the complete lookup at render time, so local copies of the HTML work too.
local path = quarto.utils.resolve_path_relative_to_document("alternatetitles.md")
local titles, labels = {}, {}
local count = 0
for line in io.lines(path) do
  local key, title = line:match("^|%s*%d+%s*|%s*(.-)%s*|%s*(.-)%s*|%s*$")
  if key then
    assert(not titles[key], "Duplicate interlude combination: " .. key)
    titles[key] = title
    count = count + 1
  end
end

-- Read the title keys in the same order as the interludes on the page.
function Header(header)
  if not header.classes:includes("interlude") then return end
  local key = header.attributes["title-key"]
  assert(key and titles[key], "Check the title-key for " .. header.identifier)
  table.insert(labels, key)
  header.attributes["title-key"] = nil
  -- The initial table of contents should give nothing away while the page loads.
  if quarto.doc.is_format("html") then
    header.attributes["data-open-label"] = pandoc.utils.stringify(header.content)
    header.content = pandoc.Inlines("Interlude " .. #labels)
  end
  return header
end

function Pandoc(doc)
  if not quarto.doc.is_format("html") then return end
  assert(count == (1 << #labels) - 1, "Check the interlude headings and " .. path)
  -- Bit zero denotes the first interlude. The page title supplies entry zero.
  local lookup = {}
  for mask = 1, (1 << #labels) - 1 do
    local open = {}
    for i, label in ipairs(labels) do
      if mask & (1 << (i - 1)) ~= 0 then table.insert(open, label) end
    end
    local key = table.concat(open, " · ")
    lookup[mask] = assert(titles[key], "Missing interlude combination: " .. key)
  end
  local json = pandoc.json.encode(lookup):gsub("<", "\\u003c")
  quarto.doc.include_text("in-header",
    '<script type="application/json" id="interlude-titles">' .. json .. '</script>')
end
