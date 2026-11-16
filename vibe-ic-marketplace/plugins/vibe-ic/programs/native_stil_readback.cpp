// SPDX-License-Identifier: Apache-2.0
// Decode through the image's OpenSTIL API; no STIL text is parsed here.
#include <stil.h>
#include <stilevalengine.h>
#include <stilsignallist.h>
#include <stilvectoreventlist.h>
#include <stilvector.h>
#include <stilvectoritem.h>
#include <fstream>
#include <iostream>
#include <sstream>
#include <stdexcept>

static void require(bool condition, const char *message) {
  if (!condition || COM_RC) throw std::runtime_error(message);
}
static std::string json(const std::string &value) {
  std::ostringstream out; out << '"';
  const char *hex = "0123456789abcdef";
  for (std::string::const_iterator i=value.begin(); i!=value.end(); ++i) {
    unsigned char c=*i;
    if (c=='"' || c=='\\') out << '\\' << c;
    else if (c<32) out << "\\u00" << hex[c>>4] << hex[c&15];
    else out << c;
  }
  out << '"'; return out.str();
}
int main(int argc, char **argv) {
  try {
    require(argc==3, "Expected STIL input and JSON output paths");
    STIL document; document.open(argv[1], STIL::OPEN_READ, 0);
    require(!COM_RC, "OpenSTIL parser refused input");
    const STILSignals *signals=document.getSignals();
    require(signals!=0, "No native Signals block");
    std::ostringstream result; result << "{\"signals\":[";
    bool first=true;
    for (STILBlock::ConstIterator i=signals->constIterator(); i.isValid(); i.next()) {
      const STILEntity &entity=*i;
      require(entity.getType()==STILEntity::Signal, "Unsupported signal declaration");
      const STILSignal &signal=static_cast<const STILSignal &>(entity);
      require(signal.getUsage()==STILSignal::In || signal.getUsage()==STILSignal::Out,
              "Unsupported signal role");
      require(signal.getFirstIndex()==-1 && signal.getLastIndex()==-1,
              "Expected scalar exported signals");
      if (!first) result << ','; first=false;
      result << "{\"name\":" << json(signal.getName()) << ",\"role\":"
             << json(signal.getUsage()==STILSignal::In ? "In" : "Out") << '}';
    }
    const STILPattern *pattern=0;
    STILBlock::ConstIterator top=document.constIterator();
    for (; top.isValid(); top.next()) {
      if ((*top).getType()==STILEntity::Pattern) {
        // Advancing a top-level OpenSTIL iterator releases this pattern body.
        pattern=&static_cast<const STILPattern &>(*top);
        break;
      }
    }
    require(pattern!=0, "No native pattern");
    require(document.getPatternRefCount(pattern->getName())==1, "Ambiguous pattern execution");
    STILEvalEngine *engine=document.getEvalEngine(pattern->getName(),1);
    require(engine!=0, "Native pattern evaluation unavailable");
    std::string period;
    result << "],\"cycles\":["; first=true;
    for (STILBlock::ConstIterator i=pattern->constIterator(); i.isValid(); i.next()) {
      const STILEntity &statement=*i;
      if (statement.getType()==STILEntity::WaveformTableRef) {
        engine->loadWaveformTable(statement.getValue());
        const STILTiming *timing=engine->getLoadedTiming();
        require(timing!=0, "No loaded native timing");
        period="";
        for (STILBlock::ConstIterator t=timing->constIterator(); t.isValid(); t.next()) {
          if ((*t).getType()==STILEntity::WaveformTable && (*t).getName()==statement.getValue()) {
            period=static_cast<const STILWaveformTable &>(*t).getPeriod().getText();
          }
        }
        require(!period.empty(), "No loaded waveform period");
      } else if (statement.getType()==STILEntity::Vector) {
        require(!period.empty(), "Vector has no waveform table");
        if (!first) result << ','; first=false;
        result << "{\"period\":" << json(period) << ",\"pins\":[";
        bool firstPin=true;
        const STILVector &vector=static_cast<const STILVector &>(statement);
        for (STILBlock::ConstIterator v=vector.constIterator(); v.isValid(); v.next()) {
          require((*v).getType()==STILEntity::VectorItem, "Unsupported native vector statement");
          const STILVectorItem &item=static_cast<const STILVectorItem &>(*v);
          const STILSignalList *pins=engine->evalSigRefExpr(*item.getSigRefExpr());
          require(pins!=0, "Cannot evaluate native signal reference");
          const STILVectorEventList *events=engine->evalWFCS(*item.getWFCS(),*pins);
          require(events!=0 && pins->getCount()==events->getCount(), "Incomplete native vector evaluation");
          for (LONG p=0; p<pins->getCount(); ++p) {
            if (!firstPin) result << ','; firstPin=false;
            const STILVectorEvent &event=(*events)[p];
            result << "{\"name\":" << json((*pins)[p].getName())
                   << ",\"wfc\":" << json(std::string(1,event.getWFC())) << ",\"events\":[";
            for (LONG e=1; e<=event.getCount(); ++e) {
              if (e>1) result << ',';
              result << "{\"event\":" << json(std::string(1,stilEventMapToChar(event.getEvent(e))))
                     << ",\"time\":" << json(event.getTime(e).getText()) << '}';
            }
            result << "]}";
          }
        }
        result << "]}";
      } else {
        require(statement.getType()==STILEntity::Ann, "Unsupported pattern execution statement");
      }
    }
    for (top.next(); top.isValid(); top.next()) {
      require((*top).getType()!=STILEntity::Pattern, "Multiple exported patterns are unsupported");
    }
    require(!COM_RC, "Native parser/evaluator reported errors");
    result << "]}\n";
    document.destroyEvalEngine(engine);
    document.close();
    require(!COM_RC, "Native close reported errors");
    std::ofstream output(argv[2]); output << result.str();
    require(output.good(), "Cannot write native readback JSON");
    return 0;
  } catch (const std::exception &error) {
    std::cerr << error.what() << '\n'; return 1;
  }
}
